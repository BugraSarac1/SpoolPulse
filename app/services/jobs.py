"""Baskı kayıtları ve gramaj muhasebesi.

Gramaj düşümü her `JobFilament` satırında `deducted_g` ile izlenir; böylece
makara değiştirme, elle düzeltme ve silme işlemleri her zaman tutarlı olarak
iade/yeniden düşüm yapar (çift düşüm olmaz).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from app.models import AmsSlot, JobFilament, PrintJob, Spool, utcnow
from app.services import print_history
from app.services import ams as ams_service
from app.services.matcher import color_distance, find_candidates, match_spool, normalize_material
from app.services.settings_service import EffectiveSettings
from app.services.threemf_parser import ParsedProject, normalize_hex, save_thumbnail
from app.timeutil import as_utc

log = logging.getLogger(__name__)


# ------------------------------------------------------------------ yardımcılar


def electricity_cost(duration_s: float, settings: EffectiveSettings) -> float:
    kwh = (duration_s / 3600.0) * (settings.printer_power_w / 1000.0)
    return round(kwh * settings.electricity_price, 2)


def resolve_spool(
    session: Session, material: str, color_hex: str, tolerance: float
) -> Tuple[Optional[int], str]:
    """Bir filament (materyal + renk) için makara bul.

    1) Aynı materyalde, renk toleransı içinde ve bir makaraya bağlı AMS slotu varsa onu kullan.
    2) Yoksa envanterde akıllı eşleştirme; yalnızca kesin (tek) sonuçta makara döner.
    """
    fam = normalize_material(material)
    best: Optional[Tuple[float, AmsSlot]] = None
    for slot in session.query(AmsSlot).filter(AmsSlot.tray_type != "").all():
        if normalize_material(slot.tray_type) != fam or not slot.tray_color:
            continue
        dist = color_distance(slot.tray_color, color_hex)
        if dist > tolerance:
            continue
        if best is None or dist < best[0]:
            best = (dist, slot)
    if best is not None:
        slot = best[1]
        if slot.spool_id is not None:
            return slot.spool_id, slot.label
        # slot bulundu ama makara seçilmemiş (Seçim Gerekli / eşleşme yok) -> atanmamış
        return None, slot.label

    spools = session.query(Spool).filter(Spool.status == "active").all()
    result = match_spool(material, color_hex, spools, tolerance=tolerance)
    if result.status == "single":
        return result.spool_id, ""
    return None, ""


# Bir filament, en yakın slottan en fazla bu kadar uzak boş bir slota kaydırılabilir.
# Aynı renk iki kez kullanılan projelerde (iki filament -> tek makara) paylaşım korunur.
SHARE_MARGIN = 10.0


@dataclass
class Resolution:
    spool_id: Optional[int]
    slot_label: str = ""
    source: str = ""  # color | "" (bulunamadı)


def _slot_usable(slot: AmsSlot) -> bool:
    return bool(slot.tray_type) and bool(slot.tray_color)


def resolve_filaments(
    session: Session, filaments: Sequence[Tuple[str, str]], tolerance: float
) -> List[Resolution]:
    """Birden çok filamenti (materyal, renk) AMS + Harici Makara slotlarına birlikte eşleştirir.

    `ams_mapping` yokken (elle yüklenen .3mf, eski firmware) kullanılır:
      1) Aynı materyal ailesi + renk toleransı içindeki slotlar aday olur (harici makara dahil).
      2) En yakın çiftler önce bağlanır; bir slot zaten alındıysa filament, kendi en iyi
         adayından en fazla SHARE_MARGIN uzak boş bir slota geçer, yoksa slotu paylaşır.
      3) Slot bulunamazsa envanterde akıllı eşleştirme (yalnızca kesin, tek sonuç).
    """
    slots = [sl for sl in session.query(AmsSlot).all() if _slot_usable(sl)]
    edges = []  # (mesafe, filament sırası, slot)
    best: dict = {}
    for i, (material, color) in enumerate(filaments):
        fam = normalize_material(material)
        for sl in slots:
            if normalize_material(sl.tray_type) != fam:
                continue
            d = color_distance(sl.tray_color, color)
            if d > tolerance:
                continue
            edges.append((d, i, sl))
            if i not in best or d < best[i][0]:
                best[i] = (d, sl)
    edges.sort(key=lambda e: (e[0], e[1], e[2].ams_id, e[2].tray_id))

    chosen: dict = {}
    taken = set()
    for d, i, sl in edges:
        if i in chosen or sl.id in taken:
            continue
        if d > best[i][0] + SHARE_MARGIN:
            continue
        chosen[i] = sl
        taken.add(sl.id)
    for i, (d, sl) in best.items():
        chosen.setdefault(i, sl)  # boş uygun slot kalmadı: en yakın slotu paylaş

    out: List[Resolution] = []
    spools = None
    bound = {sl.spool_id for sl in session.query(AmsSlot).filter(AmsSlot.spool_id.isnot(None)).all()}
    for i, (material, color) in enumerate(filaments):
        sl = chosen.get(i)
        if sl is not None:
            out.append(Resolution(sl.spool_id, sl.label, "color" if sl.spool_id else ""))
            continue
        if spools is None:
            spools = session.query(Spool).filter(Spool.status == "active").all()
        result = match_spool(material, color, spools, tolerance=tolerance, prefer_exclude=bound)
        if result.status == "single":
            out.append(Resolution(result.spool_id, "", "color"))
        else:
            out.append(Resolution(None, "", ""))
    return out


def filament_suggestions(session: Session, usage: JobFilament, tolerance: float, limit: int = 3) -> List[dict]:
    """Atanmamış satır için tek tıkla atanabilecek makaralar (aynı materyal, en yakın renk önce).

    Takılı olduğu slot satırın slotuysa ya da renk toleransın içindeyse "öneri" işaretlenir.
    """
    slot_of = {sl.spool_id: sl.label for sl in session.query(AmsSlot).filter(AmsSlot.spool_id.isnot(None)).all()}
    spools = session.query(Spool).filter(Spool.status == "active").all()
    cands = find_candidates(usage.material, usage.color_hex, spools, tolerance=max(tolerance, 100.0))
    by_id = {sp.id: sp for sp in spools}
    out = []
    for c in cands[:limit]:
        sp = by_id[c.spool_id]
        out.append({
            "spool_id": sp.id,
            "label": sp.label,
            "color_hex": sp.color_hex,
            "color_name": sp.color_name,
            "remaining_g": round(sp.remaining_g, 1),
            "distance": round(c.distance, 1),
            "slot": slot_of.get(sp.id, ""),
            "recommended": c.distance <= tolerance or (usage.ams_slot and slot_of.get(sp.id) == usage.ams_slot),
        })
    return out


def _slot_by_label(session: Session, label: str) -> Optional[AmsSlot]:
    for slot in session.query(AmsSlot).all():
        if slot.label == label:
            return slot
    return None


def apply_usage(session: Session, usage: JobFilament, spool_id: Optional[int], used_g: float) -> None:
    """Önce eski düşümü iade eder, sonra yeni makaradan yeni gramajı düşer."""
    used_g = max(0.0, round(float(used_g), 2))
    if usage.spool_id is not None and usage.deducted_g:
        old = session.get(Spool, usage.spool_id)
        if old is not None:
            old.remaining_g = round(old.remaining_g + usage.deducted_g, 2)
    usage.deducted_g = 0.0
    usage.cost = 0.0

    if usage.planned_g and usage.planned_m and used_g != usage.used_g:
        usage.used_m = round(usage.planned_m * used_g / usage.planned_g, 2)
    usage.used_g = used_g
    usage.spool_id = spool_id

    if spool_id is None:
        usage.spool_label = ""
        return
    spool = session.get(Spool, spool_id)
    if spool is None:
        usage.spool_id = None
        usage.spool_label = ""
        return
    deduct = min(max(spool.remaining_g, 0.0), used_g)
    spool.remaining_g = round(spool.remaining_g - deduct, 2)
    usage.deducted_g = round(deduct, 2)
    usage.cost = round(used_g / 1000.0 * (spool.price_per_kg or 0.0), 2)
    usage.spool_label = spool.label


def compute_needs_assignment(job: PrintJob) -> bool:
    if job.status == "running":
        return False
    if not job.filaments:
        return True  # gramaj verisi alınamadı -> kullanıcı elle girmeli
    if any(f.spool_id is None and f.used_g > 0 for f in job.filaments):
        return True
    # AMS'ten makarası bilinen ama 3MF alınamadığı için gramajı bilinmeyen satır
    return any(_grams_unknown(f) for f in job.filaments)


def _grams_unknown(usage: JobFilament) -> bool:
    return not usage.planned_g and not usage.used_g and not usage.deducted_g


# ------------------------------------------------------------------ AMS slot -> makara bağlama

TrayKey = Tuple[int, int]  # (ams_id, tray_id)


def dual_external(data: dict) -> bool:
    """Yazıcı iki harici makara bildiriyor mu? Çift nozulda (H2D/X2D/H2C) `vir_slot` 254 (yardımcı,
    sol nozul) ve 255 (ana, sağ nozul) gelir; uygulamada (255, 0) ve (255, 1) slotlarıdır."""
    vir = data.get("vir_slot") if isinstance(data, dict) else None
    return isinstance(vir, list) and any(isinstance(v, dict) and str(v.get("id")) == "255" for v in vir)


def _external_key(unit: int, slot_id: int, dual_ext: bool) -> TrayKey:
    # Bambu Studio: harici makara ams_id 255 = ana (sağ) nozul, 254 = yardımcı (sol); slot_id 0.
    # Tek nozulda tek harici makara vardır: kimliği ne gelirse gelsin (255, 0).
    return (255, 1 if slot_id == 1 or (unit == 255 and dual_ext) else 0)


def tray_key(value, has_ams: bool = True, dual_ext: bool = False) -> Optional[TrayKey]:
    """MQTT tepsi numarasını (tray_now / ams_mapping öğesi) (ams_id, tray_id) anahtarına çevirir.

    0-15 -> AMS slotu (ams_id = n // 4), 254 -> harici makara, 255 -> yüklü filament yok
    (AMS'siz yazıcıda harici makara). Sözlük biçimi {"ams_id", "slot_id"} da desteklenir.
    `dual_ext`: yazıcı iki harici makara bildiriyor (çift nozul); ams_id 255 ikinci harici slottur.
    """
    if isinstance(value, dict):
        # `ams_mapping2` (çift nozul / yeni firmware): {"ams_id": 0, "slot_id": 2}
        try:
            ams_id = int(value.get("ams_id", value.get("ams")))
            slot_id = int(value.get("slot_id", value.get("tray_id", 0)))
        except (TypeError, ValueError):
            return None
        if slot_id == 255 or ams_id < 0 or slot_id < 0:
            return None  # eşlenmemiş filament
        if ams_id in (254, 255):
            return _external_key(ams_id, slot_id, dual_ext)
        return (ams_id, slot_id)
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    if n == 254 or (n == 255 and not has_ams):
        return (255, 0)
    if 0 <= n < 16:
        return (n // 4, n % 4)
    if 16 <= n < 24:  # AMS HT: düz numara 16-23 -> ünite 128-135, tek yuva
        return (128 + n - 16, 0)
    if 128 <= n < 136:
        return (n, 0)
    return None


def _snow_key(value, dual_ext: bool) -> Optional[TrayKey]:
    """Ekstruder `snow` değeri (ünite << 8 | tepsi) -> slot anahtarı; tepsi 0xFF = yüklü filament yok."""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return None
    unit, tray = v >> 8, v & 0xFF
    if tray == 0xFF:
        return None
    if unit in (254, 255):
        return _external_key(unit, 0, dual_ext)
    if 128 <= unit < 136:
        return (unit, 0)
    if 0 <= unit < 16 and 0 <= tray < 4:
        return (unit, tray)
    return None


def extruder_tray(data: dict) -> Optional[TrayKey]:
    """Çift nozullu yazıcılarda aktif ekstruderin yüklü tepsisi (`device.extruder.info[].snow`).

    Aktif ekstruder `extruder.state` alanının 4-7. bitlerindedir (0 = sağ/ana, 1 = sol)."""
    device = data.get("device") if isinstance(data, dict) else None
    extruder = device.get("extruder") if isinstance(device, dict) else None
    info = extruder.get("info") if isinstance(extruder, dict) else None
    if not isinstance(info, list):
        return None
    entries = {}
    for e in info:
        if isinstance(e, dict) and "snow" in e:
            try:
                entries[int(e.get("id"))] = e["snow"]
            except (TypeError, ValueError):
                continue
    if not entries:
        return None
    try:
        active = (int(extruder.get("state")) >> 4) & 0xF
    except (TypeError, ValueError):
        active = 0
    if active not in entries:
        if len(entries) != 1:
            return None
        active = next(iter(entries))
    return _snow_key(entries[active], dual_external(data))


def loaded_tray(data: dict) -> Optional[TrayKey]:
    """Şu an nozula yüklü tepsi: önce `ams.tray_now`; o boşsa (çift nozulda 255 gelebilir)
    aktif ekstruderin `snow` alanı."""
    ams = data.get("ams") if isinstance(data.get("ams"), dict) else {}
    has_ams = bool(ams.get("ams") or [])
    dual_ext = dual_external(data)
    raw = str(ams.get("tray_now", "")).strip()
    if dual_ext and raw in ("254", "255"):
        # Çift nozulda 254/255 hangi harici makara ya da "boş" olduğunu söylemez: ekstrudere bak
        snow = extruder_tray(data)
        if snow is not None:
            return snow
    key = tray_key(raw, has_ams, dual_ext) if raw else None
    return key if key is not None else extruder_tray(data)


def _slot_spool(slot: AmsSlot) -> Tuple[Optional[int], str]:
    if slot.spool_id is None:
        return None, ""
    return slot.spool_id, (slot.spool.label if slot.spool is not None else "")


# Daha güvenilir kaynak, daha zayıf olanın yaptığı bağlamayı ezebilir; tersi olmaz.
SOURCE_RANK = {"": 0, "color": 1, "tray": 2, "ams_mapping": 3, "manual": 4, "refill": 5}


def _bind_usage(usage: JobFilament, slot: AmsSlot, source: str) -> bool:
    if usage.deducted_g:
        return False  # düşümü yapılmış satıra dokunma
    if SOURCE_RANK.get(usage.match_source, 0) > SOURCE_RANK.get(source, 0):
        # ör. yazıcının ams_mapping'iyle bağlanmış satırı, uygulama yeniden başladıktan sonra
        # yalnızca "o an aktif tepsiler"e bakarak başka slota taşıma
        return False
    spool_id, label = _slot_spool(slot)
    if spool_id is None and usage.spool_id is not None and usage.ams_slot == slot.label:
        # Slot geçici olarak makarasız (yazıcı yeniden açılırken AMS boş bildirdi): bilinen makara korunur.
        spool_id, label = usage.spool_id, usage.spool_label
    if (usage.ams_slot, usage.spool_id, usage.spool_label, usage.match_source) == (slot.label, spool_id, label, source):
        return False
    usage.ams_slot = slot.label
    usage.spool_id = spool_id
    usage.spool_label = label
    usage.match_source = source
    return True


def bind_ams_usage(
    session: Session,
    job: PrintJob,
    trays_used: Iterable[TrayKey],
    ams_mapping: Optional[List[Optional[TrayKey]]] = None,
) -> bool:
    """Baskıda gerçekten kullanılan AMS slotlarının makaralarını baskı kaydına bağlar.

    - 3MF'ten filament planı varsa: `ams_mapping[filament_id-1]` ile, yoksa kullanılan
      slotlarla (tek filament + tek slot ya da aynı materyal + en yakın renk) eşleştirilir.
    - 3MF yoksa: kullanılan her slot için slotun materyal/rengi ve makarasıyla bir satır açılır
      (gramaj bilinmediği için baskı bitince yalnızca gramaj istenir).
    Slot boşsa ya da envanterde karşılığı yoksa makara atanmamış kalır.
    """
    mapping = list(ams_mapping or [])
    trays_used = list(dict.fromkeys(trays_used))
    # Harici makara eşlemesi geldiyse slot kaydı henüz yoksa oluştur (makara sonradan bağlanabilsin).
    for key in [*mapping, *trays_used]:
        if key is not None and key[0] == ams_service.EXTERNAL_AMS_ID:
            ams_service.ensure_external_slot(session, key[1])
    slots = {(sl.ams_id, sl.tray_id): sl for sl in session.query(AmsSlot).all()}

    def known(key) -> bool:
        # Harici makarada yazıcı ekranından tür seçilmemiş olabilir; elle bağlanan makara yeterli.
        return key in slots and bool(slots[key].tray_type or slots[key].spool_id
                                     or key[0] == ams_service.EXTERNAL_AMS_ID)

    used = [k for k in trays_used if known(k)]
    changed = False

    planned = [u for u in job.filaments if u.planned_g]
    if planned:
        pending = []
        for usage in planned:
            idx = (usage.filament_index or 0) - 1
            key = mapping[idx] if 0 <= idx < len(mapping) else None
            if key is not None and known(key):
                # Yazıcının kendi eşlemesi kesindir: renk tutmasa bile o slot kullanılmıştır.
                changed |= _bind_usage(usage, slots[key], "ams_mapping")
            else:
                pending.append(usage)
        if pending and used:
            if len(planned) == 1 and len(used) == 1:
                changed |= _bind_usage(pending[0], slots[used[0]], "tray")
            else:
                for usage in pending:
                    fam = normalize_material(usage.material)
                    same = [slots[k] for k in used if normalize_material(slots[k].tray_type) == fam]
                    if same:
                        best = min(same, key=lambda sl: color_distance(sl.tray_color or "#FFFFFF", usage.color_hex))
                        changed |= _bind_usage(usage, best, "tray")
        if changed:
            session.flush()
        return changed

    # 3MF verisi yok: kullanılan slotlardan satır oluştur
    existing = {u.ams_slot: u for u in job.filaments}
    for key in used:
        slot = slots[key]
        usage = existing.get(slot.label)
        if usage is None:
            usage = JobFilament(
                filament_index=len(job.filaments) + 1,
                material=normalize_material(slot.tray_type) or slot.tray_type,
                color_hex=normalize_hex(slot.tray_color or "#FFFFFF"),
                planned_g=0.0,
                planned_m=0.0,
                used_g=0.0,
                used_m=0.0,
            )
            job.filaments.append(usage)
            existing[slot.label] = usage
            changed = True
        changed |= _bind_usage(usage, slot, "tray")
    if changed:
        session.flush()
    return changed


def _set_filaments_from_parsed(job: PrintJob, parsed: ParsedProject) -> None:
    job.filaments.clear()
    for f in parsed.filaments:
        job.filaments.append(
            JobFilament(
                filament_index=f.id,
                material=normalize_material(f.type) or f.type,
                color_hex=normalize_hex(f.color),
                planned_g=f.used_g,
                planned_m=f.used_m,
                used_g=0.0,
                used_m=0.0,
            )
        )


def _settle(session: Session, job: PrintJob, settings: EffectiveSettings) -> None:
    """Sonlanmış bir işin her filamentini kendi makarasından ayrı ayrı düşer.

    FINISH -> her satırın tam `planned_g` değeri, FAILED -> son ilerleme yüzdesiyle orantılı.
    Makarası bulunamayan satır "Atanmamış" kalır; diğer satırların düşümü yine yapılır.
    """
    fraction = job.fraction
    _collapse_refills(session, job)
    spool_for: dict = {}
    unresolved: List[JobFilament] = []
    for usage in job.filaments:
        spool_id = usage.spool_id
        if not usage.deducted_g and usage.match_source != "manual":
            bound = _slot_by_label(session, usage.ams_slot) if usage.ams_slot else None
            if bound is not None and bound.spool_id is not None:
                # Baskıda kullanılan slot biliniyor: o slottaki makara esas alınır.
                spool_id = bound.spool_id
            elif usage.match_source in ("ams_mapping", "tray"):
                pass  # yazıcı bu slotu kullandı; slotta makara yoksa başka makaradan düşme
            else:
                unresolved.append(usage)
        spool_for[usage.id if usage.id is not None else id(usage)] = spool_id

    if unresolved:
        # Güncel AMS durumuyla birlikte (çakışmasız) çöz; çözülemezse baskı başındaki bağlantıyı koru.
        found = resolve_filaments(
            session, [(u.material, u.color_hex) for u in unresolved], settings.match_tolerance
        )
        for usage, res in zip(unresolved, found):
            key = usage.id if usage.id is not None else id(usage)
            if res.spool_id is not None:
                spool_for[key] = res.spool_id
                usage.match_source = res.source
            if res.slot_label and not usage.ams_slot:
                usage.ams_slot = res.slot_label

    for usage in list(job.filaments):
        target = round(usage.planned_g * fraction, 2) if usage.planned_g else usage.used_g
        if usage.planned_m:
            usage.used_m = round(usage.planned_m * fraction, 2)
        deduct_with_refill(session, job, usage, spool_for[usage.id if usage.id is not None else id(usage)],
                           target, settings.match_tolerance)
    job.needs_assignment = compute_needs_assignment(job)


# ------------------------------------------------------------------ AMS Auto-Refill

REFILL_SOURCE = "refill"
REFILL_EPSILON_G = 0.01


def _collapse_refills(session: Session, job: PrintJob) -> None:
    """Önceki bölüştürmeden kalan yedek makara satırlarını iade edip siler (yeniden düşüm idempotent olsun)."""
    for usage in [u for u in job.filaments if u.refill_from]:
        if usage.spool_id is not None and usage.deducted_g:
            spool = session.get(Spool, usage.spool_id)
            if spool is not None:
                spool.remaining_g = round(spool.remaining_g + usage.deducted_g, 2)
                if spool.status == "empty" and spool.remaining_g > 0:
                    spool.status = "active"
        job.filaments.remove(usage)
    session.flush()


def _refill_event(job: PrintJob, usage: JobFilament) -> Optional[dict]:
    """Bu filament satırı için baskı sırasında kaydedilen yedek slota geçiş."""
    events = job.refills
    if not events:
        return None
    for ev in events:
        if usage.ams_slot and ev.get("from") == usage.ams_slot:
            return ev
        if usage.spool_id is not None and ev.get("from_spool") == usage.spool_id:
            return ev
    planned = [u for u in job.filaments if not u.refill_from]
    return events[0] if len(planned) == 1 else None


def find_backup_slot(session: Session, usage: JobFilament, exclude_spool: Optional[int],
                     tolerance: float) -> Optional[AmsSlot]:
    """Canlı geçiş görülmediyse: aynı AMS ünitesinde aynı materyal + renkte, dolu makaralı başka slot."""
    origin = _slot_by_label(session, usage.ams_slot) if usage.ams_slot else None
    if origin is None or origin.ams_id == ams_service.EXTERNAL_AMS_ID:
        return None  # yalnızca AMS içinde otomatik yedeğe geçiş olur; harici makarada tahmin yapılmaz
    fam = normalize_material(usage.material)
    best = None
    for slot in session.query(AmsSlot).filter(AmsSlot.spool_id.isnot(None)).all():
        if slot.id == origin.id or slot.ams_id != origin.ams_id:
            continue
        spool = slot.spool
        if spool is None or spool.id == exclude_spool or spool.status != "active" or (spool.remaining_g or 0) <= 0:
            continue
        if normalize_material(spool.material) != fam:
            continue
        dist = color_distance(spool.color_hex, usage.color_hex)
        if dist > tolerance:
            continue
        key = (dist, slot.ams_id, slot.tray_id)
        if best is None or key < best[0]:
            best = (key, slot)
    return best[1] if best else None


def deduct_with_refill(session: Session, job: PrintJob, usage: JobFilament, spool_id: Optional[int],
                       target: float, tolerance: float) -> None:
    """Gramajı düşer; ilk makara yetmediyse (ya da baskıda AMS yedek slota geçtiyse) ikiye böler.

    İlk makaranın kalanı tamamen düşülür, makara 0 g ve "Bitti" olur; aradaki fark yedek slottaki
    makaradan ayrı bir `job_filaments` satırıyla düşülür (her satırın maliyeti kendi kg fiyatıyla).
    Yedek makara: baskı sırasında kaydedilen geçişin hedef slotu, yoksa aynı AMS'teki
    aynı materyal/renkte dolu makara. Yedek bulunamazsa normal düşüm yapılır.
    """
    target = max(0.0, round(float(target or 0.0), 2))
    first = session.get(Spool, spool_id) if spool_id is not None else None
    if first is None or target <= 0:
        apply_usage(session, usage, spool_id, target)
        return
    available = round(first.remaining_g + (usage.deducted_g if usage.spool_id == first.id else 0.0), 2)
    event = _refill_event(job, usage)
    backup: Optional[Spool] = None
    backup_label = ""
    pct = 0.0
    if event is not None:
        pct = float(event.get("pct") or 0.0)
        to_slot = _slot_by_label(session, event.get("to") or "")
        cand = session.get(Spool, event["to_spool"]) if event.get("to_spool") else None
        if cand is None and to_slot is not None:
            cand = to_slot.spool
        if cand is not None and cand.id != first.id:
            backup, backup_label = cand, (event.get("to") or (to_slot.label if to_slot else ""))
    elif available + REFILL_EPSILON_G < target:
        slot = find_backup_slot(session, usage, first.id, tolerance)
        if slot is not None:
            backup, backup_label = slot.spool, slot.label
    if backup is None:
        apply_usage(session, usage, first.id, target)
        if first.status == "empty" and first.remaining_g > 0:
            first.status = "active"  # önceki bölüştürmede "Bitti" yapılmıştı; artık gerekmiyor
        return

    if available < target:
        first_part = max(0.0, available)
    elif pct > 0:
        first_part = round(target * min(pct, 100.0) / 100.0, 2)  # geçiş yüzdesine göre tahmin
    else:
        first_part = target
    first_part = round(min(first_part, target), 2)
    rest = round(target - first_part, 2)
    planned_m = usage.planned_m
    apply_usage(session, usage, first.id, first_part)
    if planned_m and target:
        usage.used_m = round(planned_m * first_part / usage.planned_g, 2) if usage.planned_g else usage.used_m
    # İlk makara fiziksel olarak bitti
    first.remaining_g = 0.0
    first.status = "empty"
    for slot in session.query(AmsSlot).filter(AmsSlot.spool_id == first.id).all():
        slot.spool_id = None
        slot.match_status = ams_service.STATUS_NOMATCH if slot.tray_type else ams_service.STATUS_EMPTY
    if rest <= 0:
        session.flush()
        return
    row = JobFilament(
        filament_index=usage.filament_index,
        material=usage.material,
        color_hex=usage.color_hex,
        planned_g=0.0,
        planned_m=0.0,
        used_g=0.0,
        used_m=round(planned_m * rest / usage.planned_g, 2) if planned_m and usage.planned_g else 0.0,
        ams_slot=backup_label,
        match_source=REFILL_SOURCE,
        refill_from=usage.ams_slot or first.label[:20],
        refill_pct=round(pct, 1),
    )
    job.filaments.append(row)
    session.flush()
    apply_usage(session, row, backup.id, rest)
    session.flush()


# ------------------------------------------------------------------ iş akışları


def create_running_job(
    session: Session,
    name: str,
    file_name: str = "",
    plate_index: int = 1,
    source: str = "printer",
    started_at: Optional[datetime] = None,
) -> PrintJob:
    job = PrintJob(
        name=name or "Adsız Baskı",
        file_name=file_name or "",
        plate_index=plate_index or 1,
        source=source,
        status="running",
        started_at=started_at or utcnow(),
    )
    session.add(job)
    session.flush()
    return job


def attach_project(
    session: Session,
    job: PrintJob,
    parsed: ParsedProject,
    thumbnails_dir: Path,
    settings: EffectiveSettings,
    ams_mapping: Optional[List[Optional[TrayKey]]] = None,
) -> PrintJob:
    """3MF verisini (gramaj, süre, görsel) bir işe bağlar. İş zaten bittiyse düşümü yapar.

    `ams_mapping`: filament -> fiziksel slot (ör. Bambu Cloud görevinden); varsa düşümden önce bağlanır.
    """
    if parsed.name and (not job.name or job.name == "Adsız Baskı"):
        job.name = parsed.name
    job.estimated_s = parsed.prediction_s or job.estimated_s
    job.plate_index = parsed.plate_index or job.plate_index
    job.file_mtime = parsed.file_mtime or job.file_mtime
    if parsed.thumbnail_png and not job.thumbnail:
        job.thumbnail = save_thumbnail(parsed.thumbnail_png, thumbnails_dir)
    placeholders_only = job.filaments and all(
        not u.planned_g and not u.deducted_g for u in job.filaments
    )
    if not job.filaments or (placeholders_only and parsed.filaments):
        _set_filaments_from_parsed(job, parsed)
        session.flush()
        # Baskı sürerken hangi makaranın kullanılacağını önden göster (ams_mapping gelince düzeltilir)
        found = resolve_filaments(
            session, [(u.material, u.color_hex) for u in job.filaments], settings.match_tolerance
        )
        for usage, res in zip(job.filaments, found):
            usage.ams_slot = res.slot_label
            if job.status == "running":
                usage.spool_id = res.spool_id
                usage.match_source = res.source
                if res.spool_id:
                    sp = session.get(Spool, res.spool_id)
                    usage.spool_label = sp.label if sp else ""
        if ams_mapping:
            bind_ams_usage(session, job, [], ams_mapping)
        if job.status != "running":
            _settle(session, job, settings)
    session.flush()
    return job


def finalize_job(
    session: Session,
    job: PrintJob,
    status: str,
    progress: float,
    settings: EffectiveSettings,
    finished_at: Optional[datetime] = None,
) -> PrintJob:
    """FINISH -> net gramaj, FAILED -> ilerleme yüzdesi ile orantılı gramaj düşer."""
    assert status in ("finished", "failed")
    job.status = status
    job.progress = 100.0 if status == "finished" else round(max(0.0, min(100.0, progress)), 1)
    job.finished_at = as_utc(finished_at) or utcnow()
    if job.source == "simulation" and job.estimated_s:
        job.duration_s = int(job.estimated_s * job.fraction)
    elif job.started_at and job.finished_at > job.started_at:
        job.duration_s = int((job.finished_at - job.started_at).total_seconds())  # gerçek geçen süre
    elif job.estimated_s:
        job.duration_s = int(job.estimated_s * job.fraction)
    job.electricity_cost = electricity_cost(job.duration_s, settings)
    # Baskı sırasında seçilmemiş slotlar _settle içinde yeniden çözülür.
    _settle(session, job, settings)
    session.flush()
    return job


def import_parsed_as_finished(
    session: Session,
    parsed: ParsedProject,
    source: str,
    thumbnails_dir: Path,
    settings: EffectiveSettings,
    file_name: str = "",
    finished_at: Optional[datetime] = None,
    started_at: Optional[datetime] = None,
    file_mtime: Optional[datetime] = None,
    status: str = "finished",
    progress: float = 100.0,
    ams_mapping: Optional[List[Optional[TrayKey]]] = None,
) -> PrintJob:
    """Yüklenen / FTPS / Bambu Cloud ile çekilen bir baskıyı sonlanmış olarak kaydeder.

    `started_at` biliniyorsa bitiş = başlangıç + 3MF'teki tahmini süre (gelecekte olamaz).
    `status="failed"` + `progress`: iptal edilen baskı, gramaj yüzdeyle orantılı düşülür.
    `ams_mapping`: filament -> fiziksel slot; varsa makara o slottan alınır.
    """
    assert status in ("finished", "failed")
    started_at, finished_at = as_utc(started_at), as_utc(finished_at)
    known_span = started_at is not None and finished_at is not None and finished_at > started_at
    prediction = timedelta(seconds=parsed.prediction_s or 0)
    if finished_at is None:
        finished_at = min(utcnow(), started_at + prediction) if started_at else utcnow()
    job = PrintJob(
        name=parsed.name or "Adsız Baskı",
        file_name=file_name or parsed.source_name,
        plate_index=parsed.plate_index,
        source=source,
        status=status,
        progress=100.0 if status == "finished" else round(max(0.0, min(100.0, progress)), 1),
        estimated_s=parsed.prediction_s,
        duration_s=parsed.prediction_s,
        finished_at=finished_at,
        file_mtime=as_utc(file_mtime),
    )
    job.started_at = started_at or finished_at - prediction
    if known_span:  # gerçek başlangıç ve bitiş biliniyor (ör. Bambu Cloud görevi)
        job.duration_s = int((finished_at - started_at).total_seconds())
    job.electricity_cost = electricity_cost(job.duration_s, settings)
    job.thumbnail = save_thumbnail(parsed.thumbnail_png, thumbnails_dir)
    session.add(job)
    _set_filaments_from_parsed(job, parsed)
    session.flush()
    if ams_mapping:
        bind_ams_usage(session, job, [], ams_mapping)
    _settle(session, job, settings)
    session.flush()
    return job


def mark_completed(session: Session, job: PrintJob, settings: EffectiveSettings) -> PrintJob:
    """Takılı kalmış (running) ya da yanlışlıkla 'failed' kapanmış baskıyı %100 tamamlandı yapar."""
    if job.status == "running":
        now = utcnow()
        # Takılı kayıt saatler sonra kapatılıyor olabilir: bitiş olarak beklenen bitişi kullan.
        return finalize_job(session, job, "finished", 100.0, settings, finished_at=min(now, job.expected_end or now))
    job.status = "finished"
    job.progress = 100.0
    _collapse_refills(session, job)
    for usage in list(job.filaments):
        if usage.planned_g:
            if usage.planned_m:
                usage.used_m = usage.planned_m
            deduct_with_refill(session, job, usage, usage.spool_id, usage.planned_g, settings.match_tolerance)
    job.needs_assignment = compute_needs_assignment(job)
    session.flush()
    return job


def assign_job(session: Session, job: PrintJob, items: Iterable[dict]) -> PrintJob:
    """Atanmamış baskıyı (veya düzeltme gereken baskıyı) makaralara atar.

    items: [{id?: int, spool_id: int|None, used_g: float, material?: str, color_hex?: str}]
    `id` yoksa yeni filament satırı eklenir (3MF verisi alınamayan baskılar için).
    """
    by_id = {f.id: f for f in job.filaments}
    for item in items:
        fid = item.get("id")
        if fid is not None and fid in by_id:
            usage = by_id[fid]
        else:
            spool = session.get(Spool, item["spool_id"]) if item.get("spool_id") else None
            usage = JobFilament(
                filament_index=len(job.filaments) + 1,
                material=item.get("material") or (spool.material if spool else "PLA"),
                color_hex=normalize_hex(item.get("color_hex") or (spool.color_hex if spool else "#FFFFFF")),
                planned_g=0.0,
                planned_m=0.0,
            )
            job.filaments.append(usage)
            session.flush()
        used_g = item.get("used_g")
        if used_g is None:
            used_g = usage.used_g
        if item.get("spool_id") != usage.spool_id:
            usage.match_source = "manual" if item.get("spool_id") else ""
        apply_usage(session, usage, item.get("spool_id"), used_g)
    job.needs_assignment = compute_needs_assignment(job)
    session.flush()
    return job


def assign_filament(
    session: Session, job: PrintJob, usage: JobFilament, spool_id: Optional[int], used_g: Optional[float] = None
) -> JobFilament:
    """Tek filament satırını makaraya bağlar ("Atanmamış" rengi tek tıkla atama).

    Biten baskıda gramaj hemen o makaradan düşülür (eski düşüm iade edilir); süren baskıda
    yalnızca bağlantı kaydedilir, düşüm baskı bitince bu makaradan yapılır.
    """
    if job.status == "running":
        spool = session.get(Spool, spool_id) if spool_id else None
        usage.spool_id = spool.id if spool else None
        usage.spool_label = spool.label if spool else ""
        usage.match_source = "manual" if spool else ""
        session.flush()
        return usage
    if used_g is None:
        used_g = usage.used_g if (usage.used_g or not usage.planned_g) else round(usage.planned_g * job.fraction, 2)
    usage.match_source = "manual" if spool_id else ""
    apply_usage(session, usage, spool_id, used_g)
    job.needs_assignment = compute_needs_assignment(job)
    session.flush()
    return usage


def reopen_job(session: Session, job: PrintJob, progress: float, note: str = "") -> PrintJob:
    """Kapatılmış bir baskıyı yeniden 'running' yapar (yazıcı elektrik kesintisinden sonra devam etti).

    Kapanışta düşülen gramajlar makaralara iade edilir; baskı bitince her makaradan yeniden
    (tam ya da orantılı) düşülür. Makara bağlantıları ve slot bilgileri korunur.
    """
    for usage in job.filaments:
        if usage.planned_g:
            apply_usage(session, usage, usage.spool_id, 0.0)
            usage.used_m = 0.0
        elif usage.deducted_g:  # gramajı elle girilmiş satır: aynen yeniden düşülecek
            used = usage.used_g
            apply_usage(session, usage, usage.spool_id, 0.0)
            usage.used_g = used
    job.status = "running"
    job.finished_at = None
    job.closed_by = ""
    job.closed_pct = 0.0
    job.progress = round(max(0.0, min(100.0, progress)), 1)
    job.duration_s = 0
    job.electricity_cost = 0.0
    job.needs_assignment = False
    if note and note not in (job.notes or ""):
        job.notes = f"{job.notes}\n{note}".strip()
    session.flush()
    return job


def delete_job(session: Session, job: PrintJob, refund: bool = False) -> None:
    if refund:
        for usage in job.filaments:
            if usage.spool_id is not None and usage.deducted_g:
                spool = session.get(Spool, usage.spool_id)
                if spool is not None:
                    spool.remaining_g = round(spool.remaining_g + usage.deducted_g, 2)
                    if spool.status == "empty" and spool.remaining_g > 0:
                        spool.status = "active"
    print_history.remember_deleted(session, job)
    session.delete(job)
    session.flush()


def unassigned_jobs(session: Session) -> List[PrintJob]:
    return (
        session.query(PrintJob)
        .filter(PrintJob.needs_assignment.is_(True))
        .order_by(PrintJob.finished_at.desc())
        .all()
    )
