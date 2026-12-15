"""Bambu Studio `.3mf` / `.gcode.3mf` ayrıştırıcı.

ZIP içindeki `Metadata/slice_info.config` XML'inden plaka bilgisi, tahmini süre ve
filament kullanımını; `Metadata/plate_N.png` dosyasından önizleme görselini okur.
"""
from __future__ import annotations

import io
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Union

from PIL import Image

SLICE_INFO = "Metadata/slice_info.config"
MODEL_SETTINGS = "Metadata/model_settings.config"
MODEL_FILE = "3D/3dmodel.model"


class ThreeMFError(ValueError):
    """Geçersiz veya okunamayan 3MF dosyası."""


@dataclass
class ParsedFilament:
    """`slice_info.config` içindeki tek bir `<filament>` satırı.

    `id`: projedeki filament numarası (1'den başlar, ardışık olmak zorunda değil: 1, 3, 5…).
    MQTT `ams_mapping[id - 1]` bu filamentin basıldığı fiziksel slottur.
    `used_g` / `used_m`: Bambu Studio'nun plaka için hesapladığı toplam kullanım
    (model + destek + renk değişimi temizliği (flush) + temizleme kulesi).
    """

    id: int
    type: str
    color: str  # #RRGGBB
    used_g: float
    used_m: float
    tray_info_idx: str = ""

    @property
    def filament_id(self) -> int:
        return self.id

    def as_dict(self) -> dict:
        return {
            "filament_id": self.id,
            "type": self.type,
            "color": self.color,
            "used_g": self.used_g,
            "used_m": self.used_m,
        }


@dataclass
class ParsedProject:
    name: str
    plate_index: int
    prediction_s: int
    weight_g: float
    filaments: List[ParsedFilament] = field(default_factory=list)
    thumbnail_png: Optional[bytes] = None
    thumbnail_name: str = ""
    printer_model: str = ""
    source_name: str = ""
    # Dosyanın yazıcıya gönderildiği an (baskı başlangıcına çok yakın) ve yazıcıdaki .3mf'nin mtime'ı
    sent_at: Optional[datetime] = None
    file_mtime: Optional[datetime] = None

    @property
    def total_g(self) -> float:
        return round(sum(f.used_g for f in self.filaments), 2)

    @property
    def is_multicolor(self) -> bool:
        return len(self.filaments) > 1

    def filament_list(self) -> List[dict]:
        """Plakada kullanılan tüm filamentler: [{filament_id, type, color, used_g, used_m}]."""
        return [f.as_dict() for f in self.filaments]


def normalize_hex(color: Optional[str]) -> str:
    """'#ff00aa', 'FF00AAFF', 'ff00aa' -> '#FF00AA'. Geçersizse '#FFFFFF'."""
    if not color:
        return "#FFFFFF"
    c = color.strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if len(c) >= 6:
        c = c[:6]
    if not re.fullmatch(r"[0-9a-fA-F]{6}", c):
        return "#FFFFFF"
    return "#" + c.upper()


def _float(value: Optional[str], default: float = 0.0) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except ValueError:
        return default


def _strip_ext(name: str) -> str:
    base = Path(name).name
    for ext in (".gcode.3mf", ".3mf", ".gcode"):
        if base.lower().endswith(ext):
            return base[: -len(ext)]
    return base


_PLATE_GCODE_RE = re.compile(r"plate_(\d+)\.gcode(?:$|[^\w])", re.IGNORECASE)
_PLATE_ANY_RE = re.compile(r"plate_(\d+)", re.IGNORECASE)


def plate_index_from_gcode(gcode_file: Optional[str]) -> Optional[int]:
    """MQTT `gcode_file` değerinden basılan plakayı çıkarır.

    'Metadata/plate_3.gcode', '/data/Metadata/plate_3.gcode' -> 3.
    Plaka bilgisi yoksa (örn. 'Model.gcode.3mf') None döner.
    """
    if not gcode_file:
        return None
    text = str(gcode_file).strip()
    match = _PLATE_GCODE_RE.search(text) or _PLATE_ANY_RE.search(Path(text.replace("\\", "/")).name)
    if not match:
        return None
    value = int(match.group(1))
    return value if value > 0 else None


def active_plate_index(gcode_file: Optional[str] = None, subtask_name: Optional[str] = None) -> Optional[int]:
    """Basılan plaka: önce `gcode_file` ('Metadata/plate_3.gcode'), sonra `subtask_name` ('X_plate_3')."""
    return plate_index_from_gcode(gcode_file) or plate_index_from_gcode(subtask_name)


def _plate_meta(plate: ET.Element) -> dict:
    return {m.get("key"): m.get("value") for m in plate.findall("metadata")}


def _project_title(zf: zipfile.ZipFile, plate_index: int) -> str:
    names = set(zf.namelist())
    if MODEL_SETTINGS in names:
        try:
            root = ET.fromstring(zf.read(MODEL_SETTINGS))
            for plate in root.findall("plate"):
                meta = {m.get("key"): m.get("value") for m in plate.findall("metadata")}
                if str(meta.get("plater_id", "")) == str(plate_index) and meta.get("plater_name"):
                    return meta["plater_name"].strip()
        except ET.ParseError:
            pass
    if MODEL_FILE in names:
        try:
            root = ET.fromstring(zf.read(MODEL_FILE))
            for meta in root.iter():
                if meta.tag.endswith("metadata") and meta.get("name") == "Title" and (meta.text or "").strip():
                    return meta.text.strip()
        except ET.ParseError:
            pass
    return ""


def _plate_thumbnail(zf: zipfile.ZipFile, names: List[str], plates: List[int]):
    """Basılan plakanın önizlemesi: plate_{N}.png -> plate_{N}_small.png -> mevcut plate_*.png."""
    name_set = set(names)
    for n in plates:
        for candidate in (f"Metadata/plate_{n}.png", f"Metadata/plate_{n}_small.png"):
            if candidate in name_set:
                return zf.read(candidate), candidate
    plate_pngs = sorted(n for n in names if re.fullmatch(r"Metadata/plate_[^/]*\.png", n))
    if plate_pngs:
        # Aynı plakaya ait başka bir varyant (örn. plate_no_light_3.png) varsa onu tercih et.
        for n in plates:
            same = [x for x in plate_pngs if re.search(rf"(?<!\d){n}(?!\d)", x)]
            if same:
                return zf.read(same[0]), same[0]
        return zf.read(plate_pngs[0]), plate_pngs[0]
    for candidate in ("Metadata/thumbnail.png", "Auxiliaries/.thumbnails/thumbnail_middle.png"):
        if candidate in name_set:
            return zf.read(candidate), candidate
    return None, ""


def _plate_filaments(plate: ET.Element) -> List[ParsedFilament]:
    """Plakadaki tüm filamentler (çok renkli baskıda her renk ayrı satır).

    Aynı `id` iki kez yazılmışsa (bazı dilimleyici sürümleri) gramajlar toplanır;
    hiç kullanılmayan (0 g / 0 m) satırlar atlanır.
    """
    by_id: dict = {}
    for f in plate.findall("filament"):
        fid = int(_float(f.get("id"), len(by_id) + 1)) or len(by_id) + 1
        used_g = _float(f.get("used_g"))
        used_m = _float(f.get("used_m"))
        if used_g <= 0 and used_m <= 0:
            continue
        if fid in by_id:
            prev = by_id[fid]
            prev.used_g = round(prev.used_g + used_g, 2)
            prev.used_m = round(prev.used_m + used_m, 2)
            continue
        by_id[fid] = ParsedFilament(
            id=fid,
            type=(f.get("type") or "PLA").strip(),
            color=normalize_hex(f.get("color")),
            used_g=round(used_g, 2),
            used_m=round(used_m, 2),
            tray_info_idx=f.get("tray_info_idx") or "",
        )
    return [by_id[k] for k in sorted(by_id)]


def parse_3mf(
    source: Union[bytes, str, Path],
    plate_index: Optional[int] = None,
    source_name: str = "",
) -> ParsedProject:
    """3MF içeriğini ayrıştırır.

    `plate_index` (MQTT `gcode_file` -> `plate_index_from_gcode`) verilirse o plakanın
    gramajı ve görseli alınır. Verilmezse G-code'u arşivde bulunan plaka, o da yoksa
    filament kullanan ilk plaka seçilir.
    """
    try:
        if isinstance(source, (bytes, bytearray)):
            zf = zipfile.ZipFile(io.BytesIO(source))
        else:
            source_name = source_name or Path(source).name
            zf = zipfile.ZipFile(str(source))
    except zipfile.BadZipFile as exc:
        raise ThreeMFError("Dosya geçerli bir 3MF (ZIP) arşivi değil.") from exc

    with zf:
        names = zf.namelist()
        if SLICE_INFO not in names:
            raise ThreeMFError(
                "Metadata/slice_info.config bulunamadı. Dosya dilimlenmiş (sliced) bir Bambu 3MF olmalı."
            )
        try:
            root = ET.fromstring(zf.read(SLICE_INFO))
        except ET.ParseError as exc:
            raise ThreeMFError(f"slice_info.config XML hatası: {exc}") from exc

        plates = root.findall("plate")
        if not plates:
            raise ThreeMFError("slice_info.config içinde plaka (plate) bulunamadı.")

        def _plate_by_index(index: int):
            return next((p for p in plates if str(_plate_meta(p).get("index")) == str(index)), None)

        chosen = None
        if plate_index is not None:
            chosen = _plate_by_index(plate_index)
            if chosen is None and len(plates) == 1:
                # Tek plakalık dilimlenmiş dosya: içindeki plaka basılan plakadır.
                chosen = plates[0]
        if chosen is None:
            # Arşivde G-code'u bulunan plaka, gerçekten dilimlenip gönderilen plakadır.
            sliced = [
                p for p in plates
                if f"Metadata/plate_{int(_float(_plate_meta(p).get('index'), 0))}.gcode" in names
            ]
            chosen = next((p for p in sliced if p.findall("filament")), None) or (sliced[0] if sliced else None)
        if chosen is None:
            chosen = next((p for p in plates if p.findall("filament")), plates[0])

        meta = _plate_meta(chosen)
        idx = int(_float(meta.get("index"), 1)) or 1

        filaments = _plate_filaments(chosen)

        # Önizleme görseli: yalnızca basılan plakaya ait görsel (sabit plate_1 yok).
        thumb_plates = [idx]
        if plate_index is not None and plate_index != idx:
            thumb_plates.append(plate_index)
        thumb_bytes, thumb_name = _plate_thumbnail(zf, names, thumb_plates)
        name = (
            (meta.get("plate_name") or "").strip()
            or _project_title(zf, idx)
            or (_strip_ext(source_name) if source_name else "")
        )
        if not name:
            objs = [o.get("name") for o in chosen.findall("object") if o.get("name")]
            name = _strip_ext(objs[0]) if objs else "Adsız Baskı"

        return ParsedProject(
            name=name,
            plate_index=idx,
            prediction_s=int(_float(meta.get("prediction"))),
            # Toplam gramaj: seçilen plakanın gerçek used_g değerlerinin toplamı.
            weight_g=round(sum(f.used_g for f in filaments), 2) if filaments else round(_float(meta.get("weight")), 2),
            filaments=filaments,
            thumbnail_png=thumb_bytes,
            thumbnail_name=thumb_name,
            printer_model=meta.get("printer_model_id", "") or "",
            source_name=source_name,
        )


def save_thumbnail(png_bytes: Optional[bytes], thumbnails_dir: Path, max_size: int = 512) -> str:
    """Görseli doğrulayıp (Pillow) küçültür ve kaydeder. Dosya adını döndürür."""
    if not png_bytes:
        return ""
    try:
        img = Image.open(io.BytesIO(png_bytes))
        img.load()
    except Exception:
        return ""
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA")
    img.thumbnail((max_size, max_size))
    thumbnails_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.png"
    img.save(thumbnails_dir / filename, format="PNG", optimize=True)
    return filename
