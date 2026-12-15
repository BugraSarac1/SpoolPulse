"""Renk mesafesi + materyal akıllı eşleştirme testleri."""
from __future__ import annotations

from dataclasses import dataclass

import pytest

from app.models import AmsSlot
from app.services import ams as ams_service
from app.services.matcher import color_distance, match_spool, normalize_material


@dataclass
class S:
    id: int
    material: str
    color_hex: str
    status: str = "active"


INVENTORY = [
    S(1, "PLA", "#161616"),  # siyah PLA
    S(2, "PETG", "#1C1C1C"),  # siyah PETG
    S(3, "PLA", "#F5F5F5"),  # beyaz PLA
    S(4, "PLA", "#FF6A13"),  # turuncu PLA
    S(5, "PLA", "#1E5AC8"),  # mavi PLA
]


def test_color_distance_basics():
    assert color_distance("#123456", "#123456") == 0
    assert color_distance("#000000", "#FFFFFF") == pytest.approx(100, abs=0.5)
    # yakın tonlar küçük, zıt renkler büyük mesafe
    assert color_distance("#000000", "#161616") < 6
    assert color_distance("#FF6A13", "#1E5AC8") > 40
    # RGBA girdi kabul edilir
    assert color_distance("000000FF", "#000000") == 0


@pytest.mark.parametrize(
    "raw,fam",
    [("PLA", "PLA"), ("PLA Basic", "PLA"), ("PLA-CF", "PLA"), ("PETG", "PETG"), ("PET-CF", "PETG"),
     ("PETG HF", "PETG"), ("PA6-CF", "PA"), ("TPU 95A", "TPU"), ("ABS", "ABS"), ("ASA", "ASA"), ("PVA", "Diğer"), ("", "")],
)
def test_normalize_material(raw, fam):
    assert normalize_material(raw) == fam


def test_single_match_auto_binds():
    r = match_spool("PLA", "#000000", INVENTORY)
    assert r.status == "single"
    assert r.spool_id == 1  # siyah PETG aynı renk ama farklı materyal -> aday değil
    r2 = match_spool("PETG", "#000000", INVENTORY)
    assert r2.status == "single" and r2.spool_id == 2


def test_multiple_matches_require_choice():
    inv = INVENTORY + [S(6, "PLA", "#101010"), S(7, "PLA", "#1A1A1A")]
    r = match_spool("PLA", "#000000", inv)
    assert r.status == "multiple"
    assert r.spool_id is None
    assert set(r.candidate_ids) == {1, 6, 7}
    # sıralama: en yakın önce
    assert r.candidates[0].distance <= r.candidates[-1].distance


def test_no_match():
    r = match_spool("PLA", "#00AE42", INVENTORY)  # yeşil yok
    assert r.status == "none" and r.spool_id is None and r.candidates == []
    r2 = match_spool("TPU", "#000000", INVENTORY)  # materyal yok
    assert r2.status == "none"


def test_inactive_spools_are_ignored():
    inv = [S(1, "PLA", "#161616", status="empty"), S(2, "PLA", "#141414", status="archived")]
    assert match_spool("PLA", "#000000", inv).status == "none"


def test_clear_winner_is_auto_selected():
    # Turuncu tepsi: biri neredeyse aynı (ΔE≈0), diğeri tolerans içinde ama uzak
    inv = [S(1, "PLA", "#FF6A13"), S(2, "PLA", "#FF2010")]
    r = match_spool("PLA", "#FF6A13", inv, tolerance=25, ambiguity_margin=10)
    assert r.status == "single" and r.spool_id == 1
    assert len(r.candidates) == 2


def test_prefer_spools_not_bound_elsewhere():
    inv = [S(1, "PLA", "#161616"), S(2, "PLA", "#141414")]
    assert match_spool("PLA", "#000000", inv).status == "multiple"
    r = match_spool("PLA", "#000000", inv, prefer_exclude=[1])
    assert r.status == "single" and r.spool_id == 2


def test_tolerance_controls_matching():
    assert match_spool("PLA", "#F98C36", INVENTORY, tolerance=20).spool_id == 4
    assert match_spool("PLA", "#F98C36", INVENTORY, tolerance=3).status == "none"


def test_ams_sync_trays_statuses(ctx, make_spool):
    black = make_spool("PLA", "#161616")
    make_spool("PLA", "#F5F5F5")
    make_spool("PLA", "#121212")  # ikinci siyah
    trays = [
        (0, 0, "PLA", "#FFFFFF"),  # tek eşleşme (beyaz)
        (0, 1, "PLA", "#000000"),  # iki siyah -> seçim gerekli
        (0, 2, "PLA", "#00AE42"),  # eşleşme yok
        (0, 3, "", ""),  # boş
    ]
    with ctx.session() as s:
        changed = ams_service.sync_trays(s, trays, tolerance=20)
        assert len(changed) == 4
        slots = {sl.tray_id: sl for sl in s.query(AmsSlot).all()}
        assert slots[0].match_status == "matched" and slots[0].spool_id is not None
        assert slots[1].match_status == "choose" and slots[1].spool_id is None
        assert len(slots[1].candidates) == 2
        assert slots[2].match_status == "nomatch"
        assert slots[3].match_status == "empty"
        # aynı rapor tekrar gelince değişiklik yok
        assert ams_service.sync_trays(s, trays, tolerance=20) == []
        # kullanıcı seçimi
        ams_service.assign_slot(s, slots[1], black)
        assert slots[1].spool_id == black and slots[1].match_status == "manual"
