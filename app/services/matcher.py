"""Akıllı makara eşleştirme: aynı materyal + CIEDE2000 renk mesafesi.

Kurallar:
  * Sadece `active` durumdaki ve aynı materyal ailesindeki makaralar aday olur.
  * Tolerans içindeki adaylar mesafeye göre sıralanır.
  * Tek aday -> `single` (otomatik bağla).
  * Birden fazla aday -> en iyi aday ikinciden `ambiguity_margin` kadar daha
    yakın değilse `multiple` (kullanıcı seçmeli), açık ara öndeyse `single`.
  * Aday yok -> `none`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Protocol, Sequence, Tuple

from app.services.threemf_parser import normalize_hex

MATERIAL_FAMILIES = ("PLA", "PETG", "TPU", "ABS", "ASA", "PA")

DEFAULT_TOLERANCE = 20.0
DEFAULT_AMBIGUITY_MARGIN = 10.0


class SpoolLike(Protocol):
    id: int
    material: str
    color_hex: str
    status: str


def normalize_material(value: Optional[str]) -> str:
    """AMS `tray_type` / slicer `type` değerlerini envanter materyal ailesine çevirir.

    'PLA Basic', 'PLA-CF', 'PLA Matte' -> PLA; 'PET-CF', 'PETG HF' -> PETG; 'PA6-CF', 'PAHT-CF' -> PA
    """
    if not value:
        return ""
    v = value.strip().upper().replace("_", "-")
    if v in ("DIĞER", "DIGER", "OTHER"):
        return "Diğer"
    head = v.replace(" ", "-").split("-")[0]
    if head.startswith("PETG") or head == "PET":
        return "PETG"
    if head.startswith("PLA"):
        return "PLA"
    if head.startswith("TPU"):
        return "TPU"
    if head.startswith("ABS"):
        return "ABS"
    if head.startswith("ASA"):
        return "ASA"
    if head.startswith("PA") and not head.startswith("PAS"):
        return "PA"
    return "Diğer"


# ---------------------------------------------------------------- renk uzayı


def hex_to_rgb(color: str) -> Tuple[int, int, int]:
    c = normalize_hex(color).lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _srgb_to_linear(c: float) -> float:
    c = c / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def hex_to_lab(color: str) -> Tuple[float, float, float]:
    r, g, b = (_srgb_to_linear(v) for v in hex_to_rgb(color))
    # sRGB -> XYZ (D65)
    x = (r * 0.4124564 + g * 0.3575761 + b * 0.1804375) / 0.95047
    y = (r * 0.2126729 + g * 0.7151522 + b * 0.0721750) / 1.00000
    z = (r * 0.0193339 + g * 0.1191920 + b * 0.9503041) / 1.08883

    def f(t: float) -> float:
        return t ** (1 / 3) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116

    fx, fy, fz = f(x), f(y), f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def ciede2000(lab1: Tuple[float, float, float], lab2: Tuple[float, float, float]) -> float:
    L1, a1, b1 = lab1
    L2, a2, b2 = lab2
    C1 = math.hypot(a1, b1)
    C2 = math.hypot(a2, b2)
    Cb = (C1 + C2) / 2
    G = 0.5 * (1 - math.sqrt(Cb**7 / (Cb**7 + 25**7)))
    a1p, a2p = (1 + G) * a1, (1 + G) * a2
    C1p, C2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
    h1p = math.degrees(math.atan2(b1, a1p)) % 360 if C1p else 0.0
    h2p = math.degrees(math.atan2(b2, a2p)) % 360 if C2p else 0.0

    dLp = L2 - L1
    dCp = C2p - C1p
    if C1p * C2p == 0:
        dhp = 0.0
    elif abs(h2p - h1p) <= 180:
        dhp = h2p - h1p
    elif h2p - h1p > 180:
        dhp = h2p - h1p - 360
    else:
        dhp = h2p - h1p + 360
    dHp = 2 * math.sqrt(C1p * C2p) * math.sin(math.radians(dhp / 2))

    Lbp = (L1 + L2) / 2
    Cbp = (C1p + C2p) / 2
    if C1p * C2p == 0:
        hbp = h1p + h2p
    elif abs(h1p - h2p) <= 180:
        hbp = (h1p + h2p) / 2
    elif h1p + h2p < 360:
        hbp = (h1p + h2p + 360) / 2
    else:
        hbp = (h1p + h2p - 360) / 2

    T = (
        1
        - 0.17 * math.cos(math.radians(hbp - 30))
        + 0.24 * math.cos(math.radians(2 * hbp))
        + 0.32 * math.cos(math.radians(3 * hbp + 6))
        - 0.20 * math.cos(math.radians(4 * hbp - 63))
    )
    d_theta = 30 * math.exp(-(((hbp - 275) / 25) ** 2))
    Rc = 2 * math.sqrt(Cbp**7 / (Cbp**7 + 25**7))
    Sl = 1 + (0.015 * (Lbp - 50) ** 2) / math.sqrt(20 + (Lbp - 50) ** 2)
    Sc = 1 + 0.045 * Cbp
    Sh = 1 + 0.015 * Cbp * T
    Rt = -math.sin(math.radians(2 * d_theta)) * Rc
    return math.sqrt(
        (dLp / Sl) ** 2 + (dCp / Sc) ** 2 + (dHp / Sh) ** 2 + Rt * (dCp / Sc) * (dHp / Sh)
    )


def color_distance(c1: str, c2: str) -> float:
    """İki hex renk arasındaki algısal fark (CIEDE2000 ΔE)."""
    return round(ciede2000(hex_to_lab(c1), hex_to_lab(c2)), 3)


# Arayüzdeki hazır renk paletiyle aynı: rozetlerde "Siyah PLA" gibi okunur ad üretmek için
COLOR_NAMES = [
    ("Siyah", "#161616"), ("Beyaz", "#F5F5F5"), ("Gri", "#8E9089"), ("Gümüş", "#A6A9AA"),
    ("Kırmızı", "#C12E1F"), ("Turuncu", "#FF6A13"), ("Sarı", "#F4EE2A"), ("Altın", "#E4BD68"),
    ("Yeşil", "#00AE42"), ("Koyu Yeşil", "#1F6B3A"), ("Mavi", "#1E5AC8"), ("Açık Mavi", "#56B7E6"),
    ("Lacivert", "#0A2240"), ("Mor", "#5E43B7"), ("Pembe", "#F55A74"), ("Kahverengi", "#7D4E2D"),
    ("Bej", "#E8D7B5"),
]


def nearest_color_name(color_hex: str) -> str:
    """'#000000' -> 'Siyah', '#FF7020' -> 'Turuncu' (CIEDE2000 ile en yakın palet rengi)."""
    lab = hex_to_lab(color_hex)
    return min(COLOR_NAMES, key=lambda item: ciede2000(lab, hex_to_lab(item[1])))[0]


# ---------------------------------------------------------------- eşleştirme


@dataclass
class MatchCandidate:
    spool_id: int
    distance: float


@dataclass
class MatchResult:
    status: str  # single | multiple | none
    spool_id: Optional[int] = None
    candidates: List[MatchCandidate] = field(default_factory=list)

    @property
    def candidate_ids(self) -> List[int]:
        return [c.spool_id for c in self.candidates]


def find_candidates(
    material: str,
    color_hex: str,
    spools: Iterable[SpoolLike],
    tolerance: float = DEFAULT_TOLERANCE,
) -> List[MatchCandidate]:
    fam = normalize_material(material)
    if not fam:
        return []
    out = []
    for s in spools:
        if getattr(s, "status", "active") != "active":
            continue
        if normalize_material(s.material) != fam:
            continue
        dist = color_distance(color_hex, s.color_hex)
        if dist <= tolerance:
            out.append(MatchCandidate(spool_id=s.id, distance=dist))
    out.sort(key=lambda c: (c.distance, c.spool_id))
    return out


def match_spool(
    material: str,
    color_hex: str,
    spools: Sequence[SpoolLike],
    tolerance: float = DEFAULT_TOLERANCE,
    ambiguity_margin: float = DEFAULT_AMBIGUITY_MARGIN,
    prefer_exclude: Iterable[int] = (),
    exclude: Iterable[int] = (),
    require_stock: bool = False,
) -> MatchResult:
    """En uygun makarayı bulur.

    `prefer_exclude`: başka AMS slotlarına zaten bağlı makaralar. Bu makaralar dışında
    aday varsa onlar tercih edilir (fiziksel olarak aynı makara iki slotta olamaz).
    `exclude`: kesinlikle aday olamayacak makaralar (AMS tekillik kuralı: 1 makara = en fazla 1 slot).
    `require_stock`: bitmiş (`remaining_g <= 0`) makaralar aday olmaz.
    """
    candidates = find_candidates(material, color_hex, spools, tolerance)
    hard = set(exclude)
    if hard:
        candidates = [c for c in candidates if c.spool_id not in hard]
    if require_stock:
        stock = {s.id: getattr(s, "remaining_g", 1.0) for s in spools}
        candidates = [c for c in candidates if (stock.get(c.spool_id) or 0.0) > 0]
    excluded = set(prefer_exclude)
    if excluded:
        free = [c for c in candidates if c.spool_id not in excluded]
        if free:
            candidates = free
    if not candidates:
        return MatchResult(status="none")
    if len(candidates) == 1:
        return MatchResult(status="single", spool_id=candidates[0].spool_id, candidates=candidates)
    if candidates[1].distance - candidates[0].distance >= ambiguity_margin:
        return MatchResult(status="single", spool_id=candidates[0].spool_id, candidates=candidates)
    return MatchResult(status="multiple", candidates=candidates)
