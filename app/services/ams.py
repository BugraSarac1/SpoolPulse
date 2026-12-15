"""AMS slot durumu ve akıllı makara bağlama."""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.models import AmsSlot, Spool
from app.services.matcher import match_spool, nearest_color_name, normalize_material
from app.services.threemf_parser import normalize_hex

EXTERNAL_AMS_ID = 255

# Slot durumları
STATUS_MATCHED = "matched"
STATUS_MANUAL = "manual"
STATUS_CHOOSE = "choose"
STATUS_NOMATCH = "nomatch"
# Envanterde aynı materyal/renkte makara var ama hepsi başka bir slotta takılı ya da bitmiş:
# bu slottaki fiziksel makara envantere henüz eklenmemiş ("Yeni Makara (Eşleşmedi)").
STATUS_NEW_SPOOL = "new_spool"
STATUS_EMPTY = "empty"
NEW_SPOOL_DEFAULT_G = 1000.0


def _to_int(v, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def extract_trays(print_data: dict) -> List[Tuple[int, int, str, str]]:
    """MQTT `print` raporundan (ams_id, tray_id, tray_type, tray_color) listesi çıkarır."""
    trays: List[Tuple[int, int, str, str]] = []
    ams_root = print_data.get("ams") or {}
    for unit in ams_root.get("ams") or []:
        ams_id = _to_int(unit.get("id"))
        for tray in unit.get("tray") or []:
            tray_id = _to_int(tray.get("id"))
            ttype = (tray.get("tray_type") or "").strip()
            color = normalize_hex(tray.get("tray_color")) if ttype and tray.get("tray_color") else ""
            trays.append((ams_id, tray_id, ttype, color))
    seen = set()
    for vt in external_trays(print_data):
        tray_id = _to_int(vt.get("id"), 254) - 254
        if tray_id not in (0, 1) or tray_id in seen:
            continue
        seen.add(tray_id)
        ttype = (vt.get("tray_type") or "").strip()
        color = normalize_hex(vt.get("tray_color")) if ttype and vt.get("tray_color") else ""
        trays.append((EXTERNAL_AMS_ID, tray_id, ttype, color))
    return trays


def external_trays(print_data: dict) -> List[dict]:
    """Harici makara(lar): tek nozulda `vt_tray` (id 254); çift nozulda (X2D/H2D) `vir_slot` listesi (254, 255)."""
    out: List[dict] = []
    vir = print_data.get("vir_slot")
    if isinstance(vir, list):
        out.extend(v for v in vir if isinstance(v, dict) and v)
    vt = print_data.get("vt_tray")
    if isinstance(vt, dict) and vt:
        out.append(vt)
    return out


def ensure_external_slot(session: Session, tray_id: int = 0) -> AmsSlot:
    """Harici makara slotu: yazıcı henüz `vt_tray` göndermemiş olsa da makara bağlanabilsin."""
    slot = (
        session.query(AmsSlot)
        .filter(AmsSlot.ams_id == EXTERNAL_AMS_ID, AmsSlot.tray_id == tray_id)
        .first()
    )
    if slot is None:
        slot = AmsSlot(ams_id=EXTERNAL_AMS_ID, tray_id=tray_id, tray_type="", tray_color="", match_status="empty")
        session.add(slot)
        session.flush()
    return slot


def _bound_elsewhere(session: Session, slot: AmsSlot) -> List[int]:
    rows = (
        session.query(AmsSlot.spool_id)
        .filter(AmsSlot.spool_id.isnot(None), AmsSlot.id != slot.id)
        .all()
    )
    return [r[0] for r in rows]


def rematch_slot(session: Session, slot: AmsSlot, tolerance: float) -> AmsSlot:
    """Slotu envanterle eşleştirir. Tekillik kuralı: 1 makara = en fazla 1 slot.

    Başka bir slota (AMS ya da Harici) bağlı makaralar ve bitmiş (`remaining_g <= 0`) makaralar
    kesinlikle aday olmaz. Uygun makara yalnızca bunlar arasındaysa slot "Yeni Makara (Eşleşmedi)"
    olur: takılan, envanterde henüz olmayan ikinci bir fiziksel makaradır.
    """
    if not slot.tray_type:
        slot.spool_id = None
        slot.match_status = STATUS_EMPTY
        slot.candidates = []
        return slot
    spools = session.query(Spool).filter(Spool.status == "active").all()
    color = slot.tray_color or "#FFFFFF"
    result = match_spool(
        slot.tray_type, color, spools, tolerance=tolerance,
        exclude=_bound_elsewhere(session, slot), require_stock=True,
    )
    slot.candidates = [{"spool_id": c.spool_id, "distance": round(c.distance, 2)} for c in result.candidates]
    if result.status == "single":
        slot.spool_id = result.spool_id
        slot.match_status = STATUS_MATCHED
    elif result.status == "multiple":
        slot.spool_id = None
        slot.match_status = STATUS_CHOOSE
    else:
        slot.spool_id = None
        # Aynı materyal/renk envanterde var ama hepsi meşgul / bitmiş mi?
        unrestricted = match_spool(slot.tray_type, color, spools, tolerance=tolerance)
        slot.match_status = STATUS_NEW_SPOOL if unrestricted.status != "none" else STATUS_NOMATCH
    return slot


def _keeper(slots: List[AmsSlot]) -> AmsSlot:
    """Aynı makaraya bağlı slotlardan hangisi makarayı tutar: elle bağlanan > AMS > harici, sonra sıra."""
    return min(slots, key=lambda sl: (sl.match_status != STATUS_MANUAL, sl.ams_id == EXTERNAL_AMS_ID,
                                      sl.ams_id, sl.tray_id))


def enforce_unique(session: Session, tolerance: float) -> List[AmsSlot]:
    """Aynı makara birden fazla slota bağlıysa (eski sürümlerden kalan klonlar) yalnızca birinde
    bırakır; diğer slotlar kuralla yeniden eşleştirilir. Değişen slotları döndürür."""
    by_spool: Dict[int, List[AmsSlot]] = {}
    for sl in session.query(AmsSlot).filter(AmsSlot.spool_id.isnot(None)).all():
        by_spool.setdefault(sl.spool_id, []).append(sl)
    changed: List[AmsSlot] = []
    for spool_id, slots in by_spool.items():
        if len(slots) < 2:
            continue
        keep = _keeper(slots)
        for sl in slots:
            if sl is keep:
                continue
            sl.spool_id = None
            session.flush()
            rematch_slot(session, sl, tolerance)
            changed.append(sl)
    if changed:
        session.flush()
    return changed


def create_spool_for_slot(session: Session, slot: AmsSlot, default_critical_g: float = 150.0,
                          weight_g: float = NEW_SPOOL_DEFAULT_G) -> Spool:
    """Slottan okunan materyal ve renkle yeni makara oluşturup slota bağlar ("+ Yeni Makara Ekle").

    Kg fiyatı, aynı materyaldeki en son eklenen makaradan alınır (yoksa 0)."""
    if not slot.tray_type:
        raise ValueError("Slotta filament yok.")
    material = normalize_material(slot.tray_type) or "Diğer"
    color = normalize_hex(slot.tray_color or "#FFFFFF")
    same = (session.query(Spool).filter(Spool.material == material)
            .order_by(Spool.created_at.desc(), Spool.id.desc()).first())
    spool = Spool(
        brand=same.brand if same is not None else "Generic",
        material=material,
        color_name=nearest_color_name(color),
        color_hex=color,
        initial_weight_g=weight_g,
        remaining_g=weight_g,
        spool_weight_g=same.spool_weight_g if same is not None else 200.0,
        price_per_kg=same.price_per_kg if same is not None else 0.0,
        critical_threshold_g=default_critical_g,
        notes=f"{slot.label} slotundan eklendi ({slot.tray_type})",
        status="active",
    )
    session.add(spool)
    session.flush()
    assign_slot(session, slot, spool.id)
    return spool


def sync_trays(session: Session, trays: List[Tuple[int, int, str, str]], tolerance: float) -> List[AmsSlot]:
    """Rapordaki tepsileri DB ile karşılaştırır, değişen slotlar için eşleştirme yapar."""
    existing: Dict[Tuple[int, int], AmsSlot] = {
        (s.ams_id, s.tray_id): s for s in session.query(AmsSlot).all()
    }
    changed: List[AmsSlot] = []
    for ams_id, tray_id, ttype, color in trays:
        slot = existing.get((ams_id, tray_id))
        if slot is None:
            slot = AmsSlot(ams_id=ams_id, tray_id=tray_id, tray_type="", tray_color="", match_status="empty")
            session.add(slot)
            session.flush()
            existing[(ams_id, tray_id)] = slot
            is_new = True
        else:
            is_new = False
        if is_new or slot.tray_type != ttype or (slot.tray_color or "") != (color or ""):
            if not ttype and slot.spool_id is not None:
                _remember(slot)
            slot.tray_type = ttype
            slot.tray_color = color
            # Önce değişen tüm slotlar serbest kalır: kullanıcı iki makaranın yerini değiştirdiyse
            # ilk slot eşleşirken diğer makara hâlâ eski slotunda "takılı" sayılmasın.
            slot.spool_id = None
            changed.append(slot)
    if changed:
        session.flush()
    for slot in changed:
        restored = _restore_previous(session, slot)
        if not restored:
            rematch_slot(session, slot, tolerance)
        slot.restored = restored  # geçici: önceki bağlantı geri geldi (bildirim gerekmez)
    if changed:
        session.flush()
    for slot in enforce_unique(session, tolerance):
        if slot not in changed:
            slot.restored = False
            changed.append(slot)
    return changed


def detach_missing_units(session: Session, present: List[int], tolerance: float) -> List[AmsSlot]:
    """Yazıcının AMS listesinde artık olmayan (sökülen) ünitelerin slotlarını boşaltır.

    Makaralar serbest kalır (başka slota takılınca eşleşebilsin); son bağlantı hatırlanır, ünite
    aynı makaralarla geri takılınca eski bağlantılar geri gelir."""
    out: List[AmsSlot] = []
    keep = set(present)
    for slot in session.query(AmsSlot).filter(AmsSlot.ams_id != EXTERNAL_AMS_ID).all():
        if slot.ams_id in keep or (not slot.tray_type and slot.spool_id is None):
            continue
        if slot.spool_id is not None:
            _remember(slot)
        slot.tray_type = ""
        slot.tray_color = ""
        rematch_slot(session, slot, tolerance)
        out.append(slot)
    if out:
        session.flush()
    return out


def _remember(slot: AmsSlot) -> None:
    slot.last_spool_id = slot.spool_id
    slot.last_tray_type = slot.tray_type
    slot.last_tray_color = slot.tray_color or ""
    slot.last_match_status = slot.match_status


def _restore_previous(session: Session, slot: AmsSlot) -> bool:
    """Slot boşalıp aynı tür + renkle geri geldiyse önceki makarayı (elle seçim dahil) geri bağlar.

    Yazıcı elektrik kesintisinden sonra açılırken AMS tepsilerini bir an boş bildirebilir;
    bu, kullanıcının "Seçim Gerekli" slotta yaptığı seçimi silmemeli.
    """
    if not slot.tray_type or slot.last_spool_id is None:
        return False
    if (slot.tray_type, slot.tray_color or "") != (slot.last_tray_type, slot.last_tray_color or ""):
        return False
    spool = session.get(Spool, slot.last_spool_id)
    if spool is None or spool.status != "active" or (spool.remaining_g or 0.0) <= 0:
        return False
    if session.query(AmsSlot).filter(AmsSlot.spool_id == spool.id, AmsSlot.id != slot.id).first():
        return False  # bu arada başka slota bağlanmış
    slot.spool_id = spool.id
    slot.match_status = slot.last_match_status or "matched"
    slot.candidates = []
    return True


def assign_slot(session: Session, slot: AmsSlot, spool_id: Optional[int]) -> AmsSlot:
    """Kullanıcının elle makara bağlaması / bağlantıyı kaldırması."""
    if spool_id is None:
        slot.spool_id = None
        slot.match_status = "nomatch" if slot.tray_type else "empty"
        session.flush()
        return slot
    # aynı makara başka slotta bağlıysa oradan çöz
    for other in session.query(AmsSlot).filter(AmsSlot.spool_id == spool_id, AmsSlot.id != slot.id).all():
        # Makara fiziksel olarak tek slotta olabilir: diğer slottaki aynı renkli makara envanterde yok.
        other.spool_id = None
        other.match_status = STATUS_NEW_SPOOL if other.tray_type else STATUS_EMPTY
    slot.spool_id = spool_id
    slot.match_status = STATUS_MANUAL
    session.flush()
    return slot


def rematch_all(session: Session, tolerance: float) -> None:
    """Envanter değişince bağlı olmayan slotları yeniden dener."""
    enforce_unique(session, tolerance)
    for slot in session.query(AmsSlot).filter(AmsSlot.spool_id.is_(None), AmsSlot.tray_type != "").all():
        rematch_slot(session, slot, tolerance)
    session.flush()
