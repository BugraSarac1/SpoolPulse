"""Bambu Lab printer model detection and per-model capabilities.

Detection sources, strongest first:

1. Manual choice in Settings (``printer_model`` setting).
2. MQTT ``info`` / ``get_version`` reply: ``module[].product_name`` ("Bambu Lab P1S", "Bambu Lab H2D" …),
   or for older firmware ``hw_ver`` + ``project_name`` (AP05 + "" = X1C, AP04 + C12 = P1S …).
3. Bambu Cloud device list (``dev_product_name``: "X1 Carbon", "P1S" …).
4. Serial number prefix: a *hint* only (Bambu does not document it).

An unrecognised but named printer is shown under its real name with safe defaults; it is never
reported as an "unknown model" when the printer told us its name.

Sources: community reverse engineering (ha-bambulab, OpenBambuAPI). Unofficial.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Dict, Iterable, List, Optional, Tuple

AMS = "AMS"
AMS_LITE = "AMS Lite"
AMS_2_PRO = "AMS 2 Pro"
AMS_HT = "AMS HT"

# FTPS search order. X1/H2/X2/P2 keep cloud/Studio jobs in /cache; P1/A1 write to the SD card root.
# Body style, used for the printer icon in the UI and the macOS menu bar
FORM_OPEN = "open"  # open-frame bed slinger: A1, A1 mini, A2 …
FORM_ENCLOSED = "enclosed"  # enclosed CoreXY box: X, P and H series

DIRS_CACHE_FIRST = ("/cache", "/", "/model")
DIRS_ROOT_FIRST = ("/", "/cache", "/model")

AMS_HT_BASE = 128  # AMS HT unit ids are 128..135 (one tray each)


DEFAULT_AVG_WATTS = 120  # model bilinmiyorsa


@dataclass(frozen=True)
class PrinterModel:
    key: str  # stable id: X1C, A1MINI, H2D …
    name: str  # marketing name without the brand: "X1 Carbon", "A1 mini"
    family: str  # x1 | p1 | p2 | a1 | h2 | x2 | unknown
    dual_nozzle: bool = False
    chamber_temp: bool = False  # has a chamber temperature sensor
    ams_types: Tuple[str, ...] = (AMS, AMS_2_PRO, AMS_HT)
    max_ams_units: int = 4
    ftps_dirs: Tuple[str, ...] = DIRS_CACHE_FIRST
    known: bool = True
    # Tipik PLA baskısında ortalama çekilen güç (W): ısınma tepeleri değil, baskı boyunca ortalama
    avg_watts: int = DEFAULT_AVG_WATTS

    @property
    def display_name(self) -> str:
        return f"Bambu Lab {self.name}"

    @property
    def form_factor(self) -> str:
        return form_factor_for(self.family)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["display_name"] = self.display_name
        d["form_factor"] = self.form_factor
        d["ams_types"] = list(self.ams_types)
        d["ftps_dirs"] = list(self.ftps_dirs)
        return d


_FULL_AMS = (AMS, AMS_2_PRO, AMS_HT)
_A1_AMS = (AMS_LITE, AMS, AMS_2_PRO, AMS_HT)

MODELS: Dict[str, PrinterModel] = {m.key: m for m in (
    PrinterModel("X1", "X1", "x1", chamber_temp=True, avg_watts=115),
    PrinterModel("X1C", "X1 Carbon", "x1", chamber_temp=True, avg_watts=115),
    PrinterModel("X1E", "X1E", "x1", chamber_temp=True, avg_watts=130),
    PrinterModel("P1P", "P1P", "p1", ftps_dirs=DIRS_ROOT_FIRST, avg_watts=115),
    PrinterModel("P1S", "P1S", "p1", ftps_dirs=DIRS_ROOT_FIRST, avg_watts=115),
    # P2S: tampon 4 AMS 2 Pro + 4 AMS HT (8 ünite, 20 yuva) alır
    PrinterModel("P2S", "P2S", "p2", chamber_temp=True, max_ams_units=8, avg_watts=120),
    # A1 serisi: tek AMS Lite ya da (firmware 01.07+, A1 hub ile) en çok 4 AMS / AMS 2 Pro / AMS HT;
    # AMS Lite diğerleriyle karıştırılamaz
    PrinterModel("A1", "A1", "a1", ams_types=_A1_AMS, ftps_dirs=DIRS_ROOT_FIRST, avg_watts=130),
    PrinterModel("A1MINI", "A1 mini", "a1", ams_types=_A1_AMS, ftps_dirs=DIRS_ROOT_FIRST, avg_watts=95),
    PrinterModel("H2D", "H2D", "h2", dual_nozzle=True, chamber_temp=True, max_ams_units=12, avg_watts=185),
    PrinterModel("H2DPRO", "H2D Pro", "h2", dual_nozzle=True, chamber_temp=True, max_ams_units=12, avg_watts=185),
    PrinterModel("H2C", "H2C", "h2", dual_nozzle=True, chamber_temp=True, max_ams_units=12, avg_watts=185),
    PrinterModel("H2S", "H2S", "h2", chamber_temp=True, max_ams_units=12, avg_watts=170),
    PrinterModel("X2D", "X2D", "x2", dual_nozzle=True, chamber_temp=True, max_ams_units=12, avg_watts=185),
)}

# The order users see in the manual model picker
PICKER_ORDER = ["X1C", "X1", "X1E", "P1S", "P1P", "P2S", "A1", "A1MINI", "H2D", "H2DPRO", "H2C", "H2S", "X2D"]

# Alias (normalised: upper case, no spaces/dashes, "BAMBULAB" removed) -> key
_ALIASES = {
    "X1CARBON": "X1C", "X1C": "X1C", "X1": "X1", "X1E": "X1E",
    "P1P": "P1P", "P1S": "P1S", "P2S": "P2S",
    "A1": "A1", "A1MINI": "A1MINI",
    "H2D": "H2D", "H2DPRO": "H2DPRO", "H2C": "H2C", "H2S": "H2S", "X2D": "X2D",
    # Bambu Studio / cloud model ids
    "BLP001": "X1C", "BLP002": "X1", "C11": "P1P", "C12": "P1S", "C13": "X1E", "N1": "A1MINI", "N2S": "A1",
    "O1D": "H2D",
}

# Serial prefix hints (widely reported by the community, not documented by Bambu Lab)
SERIAL_PREFIXES = {
    "00M": "X1C", "03W": "X1E", "01S": "P1P", "01P": "P1S", "030": "A1MINI", "039": "A1", "094": "H2D",
}

SOURCE_MANUAL = "manual"
SOURCE_PRINTER = "printer"  # MQTT get_version
SOURCE_CLOUD = "cloud"
SOURCE_SERIAL = "serial"


def _norm(text: str) -> str:
    t = re.sub(r"(?i)^\s*bambu\s*lab\s*", "", str(text or ""))
    return re.sub(r"[\s_\-]+", "", t).upper()


def _clean_name(text: str) -> str:
    return re.sub(r"(?i)^\s*bambu\s*lab\s*", "", str(text or "")).strip()


def form_factor_for(family_or_name: str) -> str:
    """A series (A1, A1 mini, A2 …) are open-frame bed slingers; X, P and H series are enclosed."""
    text = _clean_name(family_or_name).strip().lower()
    return FORM_OPEN if text.startswith("a") else FORM_ENCLOSED


def get_model(key: str) -> Optional[PrinterModel]:
    return MODELS.get((key or "").upper())


def from_name(name: str) -> Optional[PrinterModel]:
    """'Bambu Lab A1 mini', 'X1 Carbon', 'C12', 'H2D Pro' -> model. Unknown but non-empty names
    produce a dynamic model that keeps the printer's own name."""
    if not str(name or "").strip():
        return None
    key = _ALIASES.get(_norm(name))
    if key:
        return MODELS[key]
    return unknown_model(_clean_name(name))


def unknown_model(name: str) -> PrinterModel:
    """A model we have no table entry for (e.g. a newer series): real name, cautious defaults."""
    key = _norm(name) or "UNKNOWN"
    fam = key[:2].lower() if re.match(r"^[A-Z]\d", key) else "unknown"
    # Families we know (h2/x2 are dual-capable, but only the table can say dual) keep their basics
    base = next((m for m in MODELS.values() if m.family == fam), None)
    return PrinterModel(
        key=key, name=name or key, family=fam,
        dual_nozzle=False,
        chamber_temp=base.chamber_temp if base else False,
        ams_types=base.ams_types if base else _FULL_AMS,
        max_ams_units=base.max_ams_units if base else 4,
        ftps_dirs=base.ftps_dirs if base else DIRS_CACHE_FIRST,
        known=False,
        avg_watts=base.avg_watts if base else DEFAULT_AVG_WATTS,
    )


def from_serial(serial: str) -> Optional[PrinterModel]:
    key = SERIAL_PREFIXES.get((serial or "").strip().upper()[:3])
    return MODELS.get(key) if key else None


def from_modules(modules: Iterable[dict]) -> Optional[PrinterModel]:
    """MQTT `get_version` module list -> model (product_name first, then legacy hw_ver rules)."""
    mods = [m for m in (modules or []) if isinstance(m, dict)]
    for m in mods:
        product = str(m.get("product_name") or "").strip()
        if product and "AMS" not in product.upper():
            return from_name(product)
    for m in mods:
        hw = str(m.get("hw_ver") or "")
        if not hw.startswith("AP0"):
            continue
        project = str(m.get("project_name") or "")
        if hw == "AP02":
            return MODELS["X1E"]
        if project == "N1":
            return MODELS["A1MINI"]
        if hw == "AP04" and project in ("C11", "C12"):
            return MODELS["P1P" if project == "C11" else "P1S"]
        if hw == "AP05":
            if project == "N2S":
                return MODELS["A1"]
            if project == "":
                return MODELS["X1C"]
        if project and _ALIASES.get(_norm(project)):
            return MODELS[_ALIASES[_norm(project)]]
    return None


def ams_unit_types(modules: Iterable[dict]) -> Dict[int, str]:
    """`get_version` modules -> {AMS unit id: type}. 'ams/0' AMS, 'ams_f1/0' AMS Lite,
    'n3f/1' AMS 2 Pro, 'n3s/128' AMS HT. Placeholder entries (no serial) are ignored."""
    prefixes = {"ams": AMS, "ams_f1": AMS_LITE, "n3f": AMS_2_PRO, "n3s": AMS_HT}
    out: Dict[int, str] = {}
    for m in modules or []:
        if not isinstance(m, dict):
            continue
        prefix, sep, idx = str(m.get("name") or "").partition("/")
        if not sep or prefix not in prefixes or str(m.get("sn") or "").strip() in ("", "N/A"):
            continue
        try:
            out[int(idx)] = prefixes[prefix]
        except ValueError:
            continue
    return out


# AMS durum raporundaki `info` (onaltılık metin): 0-3. bitler ünite tipi, 8-11. bitler bağlı olduğu
# ekstruder (0 sağ/ana, 1 sol, 0xE Filament Track Switch ile ikisi birden). Kaynak: Bambu Studio DevFilaSystem.
_INFO_TYPES = {1: AMS, 2: AMS_LITE, 3: AMS_2_PRO, 4: AMS_HT, 5: AMS_LITE}
NOZZLE_RIGHT, NOZZLE_LEFT, NOZZLE_BOTH = "right", "left", "both"


def ams_info(value) -> Tuple[str, str]:
    """AMS ünitesinin `info` alanı -> (tip, nozul). Bilinmeyen alanlar boş döner."""
    if value is None or value == "":
        return "", ""
    try:
        bits = int(value, 16) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        return "", ""
    kind = _INFO_TYPES.get(bits & 0xF, "")
    ext = (bits >> 8) & 0xF
    nozzle = {0: NOZZLE_RIGHT, 1: NOZZLE_LEFT, 0xE: NOZZLE_BOTH}.get(ext, "")
    return kind, nozzle


@dataclass
class Detection:
    model: Optional[PrinterModel]
    source: str = ""  # manual | printer | cloud | serial | ""
    reported_name: str = ""  # what the printer / cloud called itself

    def as_dict(self) -> dict:
        if self.model is None:
            return {"key": "", "name": "", "display_name": "", "known": False, "source": "", "form_factor": FORM_ENCLOSED,
                    "avg_watts": DEFAULT_AVG_WATTS,
                    "dual_nozzle": False, "chamber_temp": False, "ams_types": [], "max_ams_units": 4}
        return {**self.model.as_dict(), "source": self.source}


def detect(serial: str = "", manual: str = "", reported: str = "", cloud_product: str = "") -> Detection:
    """Pick the model. `reported`: name stored from the printer's get_version reply."""
    if manual:
        m = get_model(manual) or from_name(manual)
        if m is not None:
            return Detection(m, SOURCE_MANUAL, reported)
    if reported:
        return Detection(from_name(reported), SOURCE_PRINTER, reported)
    if cloud_product:
        return Detection(from_name(cloud_product), SOURCE_CLOUD, cloud_product)
    m = from_serial(serial)
    if m is not None:
        return Detection(m, SOURCE_SERIAL)
    return Detection(None)


def picker_options() -> List[dict]:
    return [{"key": k, "display_name": MODELS[k].display_name} for k in PICKER_ORDER]


# ---------------------------------------------------------------------------- live values


def _unpack(value) -> Tuple[Optional[float], Optional[float]]:
    """H2/X2 pack temperatures: low 16 bits current, high 16 bits target."""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return None, None
    return float(v & 0xFFFF), float((v >> 16) & 0xFFFF)


def _num(value) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@dataclass
class Nozzle:
    id: int  # 0 = right (main), 1 = left
    label: str
    temp: Optional[float] = None
    target: Optional[float] = None
    active: bool = False
    diameter: str = ""


def nozzles(state: dict, model: Optional[PrinterModel] = None) -> List[dict]:
    """One entry per nozzle. Dual-nozzle printers report `device.extruder.info[]`."""
    device = state.get("device") if isinstance(state.get("device"), dict) else {}
    extruder = device.get("extruder") if isinstance(device.get("extruder"), dict) else {}
    info = extruder.get("info") if isinstance(extruder.get("info"), list) else []
    diameters = {}
    noz = device.get("nozzle") if isinstance(device.get("nozzle"), dict) else {}
    for n in noz.get("info") or []:
        if isinstance(n, dict) and "id" in n:
            diameters[int(_num(n.get("id")) or 0)] = str(n.get("diameter") or "")
    entries = [e for e in info if isinstance(e, dict) and "id" in e]
    dual = (model.dual_nozzle if model else False) or len(entries) > 1
    if dual and entries:
        state_bits = _num(extruder.get("state"))
        active_idx = (int(state_bits) >> 4) & 0xF if state_bits is not None else None
        out = []
        for e in sorted(entries, key=lambda e: int(_num(e.get("id")) or 0))[:2]:
            i = int(_num(e.get("id")) or 0)
            cur, tgt = _unpack(e.get("temp"))
            out.append(asdict(Nozzle(i, "right" if i == 0 else "left", cur, tgt, active_idx == i, diameters.get(i, ""))))
        return out
    return [asdict(Nozzle(0, "main", _num(state.get("nozzle_temper")), _num(state.get("nozzle_target_temper")),
                          True, diameters.get(0, str(state.get("nozzle_diameter") or ""))))]


def chamber_temp(state: dict) -> Optional[float]:
    device = state.get("device") if isinstance(state.get("device"), dict) else {}
    ctc = device.get("ctc") if isinstance(device.get("ctc"), dict) else {}
    if isinstance(ctc.get("info"), dict) and "temp" in ctc["info"]:
        return _unpack(ctc["info"]["temp"])[0]
    return _num(state.get("chamber_temper"))


def bed_temps(state: dict) -> Tuple[Optional[float], Optional[float]]:
    if state.get("bed_temper") is not None:
        return _num(state.get("bed_temper")), _num(state.get("bed_target_temper"))
    device = state.get("device") if isinstance(state.get("device"), dict) else {}
    bed = device.get("bed") if isinstance(device.get("bed"), dict) else {}
    if isinstance(bed.get("info"), dict) and "temp" in bed["info"]:
        return _unpack(bed["info"]["temp"])
    return None, None


def ams_unit_name(ams_id: int, unit_type: str = "") -> str:
    """AMS 1, AMS 2 … ; AMS HT units (ids 128+) are AMS HT 1, AMS HT 2 …"""
    if ams_id >= AMS_HT_BASE:
        return f"AMS HT {ams_id - AMS_HT_BASE + 1}"
    return f"AMS {ams_id + 1}"
