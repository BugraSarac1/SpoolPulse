"""Farklı yazıcı / AMS kurulumları: çift nozul harici makaraları, aktif tepsi (`snow`), AMS `info`
bitleri, sökülen AMS ve yer değiştiren makaralar.

Biçimler Bambu Studio kaynağından (DevFilaSystem, DevExtruderSystem, SelectMachine):
  * harici makara: ams_id 255 = ana (sağ) nozul, 254 = yardımcı (sol); ams_mapping2'de slot_id 0
  * ekstruder `snow` = ünite << 8 | tepsi; aktif ekstruder `extruder.state` 4-7. bitler
  * AMS `info`: 0-3. bitler tip (1 AMS, 2 Lite, 3 AMS 2 Pro, 4 HT), 8-11. bitler nozul (0 sağ, 1 sol, E ikisi)
"""
from __future__ import annotations

import pytest

from app.models import AmsSlot, PrintJob, Spool
from app.services import jobs as job_service
from app.services import printer_models as pm
from app.services import settings_service
from app.services.threemf_builder import FilamentSpec, build_3mf
from app.services.threemf_parser import parse_3mf

VIR = [{"id": "254", "tray_type": "TPU", "tray_color": "00FF00FF"},
       {"id": "255", "tray_type": "PETG", "tray_color": "FF7A1AFF"}]


def _ams(units):
    """units: [(ams_id, info_hex, [(type, color), ...])]"""
    return {"ams": [{"id": str(a), "info": info, "tray": [{"id": str(i), "tray_type": t, "tray_color": c + "FF"}
                                                          for i, (t, c) in enumerate(trays)]}
                    for a, info, trays in units]}


def _extruder(active, snow):
    return {"extruder": {"state": 2 | (active << 4), "info": [
        {"id": i, "snow": snow.get(i, 0xFFFF), "temp": 0} for i in (0, 1)]}}


# ------------------------------------------------------------------ çözümleyiciler


def test_external_mapping_on_dual_nozzle():
    assert job_service.tray_key({"ams_id": 255, "slot_id": 0}, True, dual_ext=True) == (255, 1)  # ana / sağ
    assert job_service.tray_key({"ams_id": 254, "slot_id": 0}, True, dual_ext=True) == (255, 0)  # yardımcı / sol
    # tek nozulda tek harici makara vardır
    assert job_service.tray_key({"ams_id": 255, "slot_id": 0}) == (255, 0)
    assert job_service.tray_key({"ams_id": 254, "slot_id": 0}) == (255, 0)
    assert job_service.tray_key({"ams_id": 255, "slot_id": 255}, True, dual_ext=True) is None
    assert job_service.dual_external({"vir_slot": VIR}) and not job_service.dual_external({"vir_slot": VIR[:1]})


def test_loaded_tray_uses_snow_when_tray_now_is_empty():
    base = {"ams": {"ams": [{"id": "0"}], "tray_now": "255"}, "vir_slot": VIR}
    assert job_service.loaded_tray({**base, "device": _extruder(1, {1: 0x0102})}) == (1, 2)
    assert job_service.loaded_tray({**base, "device": _extruder(0, {0: 0xFF00})}) == (255, 1)  # sağ harici
    assert job_service.loaded_tray({**base, "device": _extruder(1, {1: 0xFE00})}) == (255, 0)  # sol harici
    assert job_service.loaded_tray({**base, "device": _extruder(0, {0: 0x8000})}) == (128, 0)  # AMS HT
    assert job_service.loaded_tray({**base, "device": _extruder(0, {0: 0xFFFF})}) is None
    # tray_now geçerliyse (gerçek X2D böyle gönderiyor) o kullanılır
    assert job_service.loaded_tray({**base, "ams": {"ams": [{"id": "0"}], "tray_now": "1"},
                                    "device": _extruder(0, {0: 0x0003})}) == (0, 1)
    # tek nozul: eski tray_now yolu değişmedi
    assert job_service.loaded_tray({"ams": {"ams": [{"id": "0"}], "tray_now": "128"}}) == (128, 0)
    assert job_service.loaded_tray({"ams": {"ams": [], "tray_now": "255"}}) == (255, 0)


def test_ams_info_bits():
    assert pm.ams_info("103") == ("AMS 2 Pro", "left")
    assert pm.ams_info("4") == ("AMS HT", "right")
    assert pm.ams_info("e01") == ("AMS", "both")
    assert pm.ams_info("2") == ("AMS Lite", "right")
    assert pm.ams_info(None) == ("", "") and pm.ams_info("zz") == ("", "")


# ------------------------------------------------------------------ yazıcı veri yolu


@pytest.fixture
def x2d(ctx, make_spool):
    m = ctx.manager
    m.mode = "real"
    m.ingest({"info": {"command": "get_version", "module": [{"name": "ota", "product_name": "Bambu Lab X2D"}]}})
    units = [(0, "3", [("PLA", "161616"), ("PLA", "F5F5F5"), ("PLA", "FF6A13"), ("PLA", "1E5BD8")]),
             (1, "103", [("PETG", "2FA84F"), ("PETG", "D81E1E"), ("PLA", "F2C80F"), ("PLA", "8A2BE2")])]
    ids = {}
    for a, _, trays in units:
        for t, (mat, col) in enumerate(trays):
            ids[(a, t)] = make_spool(mat, "#" + col)
    ids["left"] = make_spool("TPU", "#00FF00")
    ids["right"] = make_spool("PETG", "#FF7A1A")
    report = {"ams": _ams(units), "vir_slot": VIR}
    m.ingest({"print": {"command": "push_status", "gcode_state": "IDLE", **report}})
    return m, ids, report


def _print(ctx, m, report, name, specs, mapping2, steps):
    blob = build_3mf(name, specs)

    def attach(job_id, data):
        with ctx.session() as s:
            job_service.attach_project(s, s.get(PrintJob, job_id), parse_3mf(blob), ctx.config.thumbnails_dir,
                                       settings_service.effective(s, ctx.config))
        m.tracker.bind_ams()

    m.tracker.on_job_started = attach
    if mapping2 is not None:
        m.ingest({"print": {"command": "project_file", "subtask_name": name, "param": "Metadata/plate_1.gcode",
                            "ams_mapping": [-1] * len(mapping2), "ams_mapping2": mapping2}})
    for pct, active, snow in steps:
        r = {**report, "ams": {**report["ams"], "tray_now": "255"}}
        m.ingest({"print": {"command": "push_status", "gcode_state": "RUNNING", "subtask_name": name,
                            "gcode_file": "/data/Metadata/plate_1.gcode", "mc_percent": pct, "layer_num": pct,
                            "device": _extruder(active, snow), **r}})
    m.ingest({"print": {"command": "push_status", "gcode_state": "FINISH", "subtask_name": name,
                        "mc_percent": 100, **report}})
    with ctx.session() as s:
        job = s.query(PrintJob).order_by(PrintJob.id.desc()).first()
        return [(f.ams_slot, f.spool_id) for f in job.filaments]


def _left(ctx, spool_id):
    with ctx.session() as s:
        return s.get(Spool, spool_id).remaining_g


def test_x2d_main_external_spool_is_deducted_not_the_left_one(ctx, x2d):
    m, ids, report = x2d
    rows = _print(ctx, m, report, "Sağ Harici",
                  [FilamentSpec(type="PLA", color="#161616", used_g=10.0),
                   FilamentSpec(type="PETG", color="#FF7A1A", used_g=20.0)],
                  [{"ams_id": 0, "slot_id": 0}, {"ams_id": 255, "slot_id": 0}],
                  [(20, 0, {0: 0x0000}), (60, 0, {0: 0xFF00})])
    assert rows == [("A1", ids[(0, 0)]), ("Harici 2", ids["right"])]
    assert _left(ctx, ids["right"]) == 980.0 and _left(ctx, ids["left"]) == 1000.0


def test_x2d_touchscreen_print_tracks_tray_through_snow(ctx, x2d):
    """Dokunmatik ekrandan başlatılan baskıda project_file (ams_mapping) gelmez: slot `snow`'dan okunur.
    B2 ile aynı renkte iki makara olsa bile kullanılan slotun makarası seçilmeli."""
    m, ids, report = x2d
    rows = _print(ctx, m, report, "Ekran", [FilamentSpec(type="PETG", color="#D81E1E", used_g=12.0)], None,
                  [(30, 1, {1: 0x0101})])
    assert rows == [("B2", ids[(1, 1)])]
    with ctx.session() as s:
        job = s.query(PrintJob).order_by(PrintJob.id.desc()).first()
        assert [f.match_source for f in job.filaments] == ["tray"]


def test_ams_view_shows_nozzle_type_and_active_slot(ctx, x2d):
    m, ids, report = x2d
    m.ingest({"print": {"command": "push_status", "gcode_state": "RUNNING", "mc_percent": 5, "layer_num": 2,
                        "device": _extruder(1, {1: 0x0102}), **report}})
    view = m.snapshot()["ams"]
    units = {u["id"]: u for u in view["units"]}
    assert (units[0]["type"], units[0]["nozzle"]) == ("AMS 2 Pro", "right")
    assert (units[1]["type"], units[1]["nozzle"]) == ("AMS 2 Pro", "left")
    assert [s["label"] for u in view["units"] for s in u["slots"] if s["active"]] == ["B3"]
    assert [(e["label"], e["nozzle"]) for e in view["externals"]] == [("Harici", "left"), ("Harici 2", "right")]


def test_single_nozzle_ams_ht_is_shown_active(ctx):
    m = ctx.manager
    m.mode = "real"
    m.ingest({"print": {"command": "push_status", "gcode_state": "RUNNING", "mc_percent": 10, "layer_num": 3,
                        "ams": {**_ams([(0, "3", [("PLA", "161616")]), (128, "4", [("PETG", "1C1C1C")])]),
                                "tray_now": "128"}}})
    view = m.snapshot()["ams"]
    assert [s["label"] for u in view["units"] for s in u["slots"] if s["active"]] == ["HT1"]
    assert all(u["nozzle"] == "" for u in view["units"])


def test_removed_ams_is_hidden_frees_spools_and_comes_back(ctx, make_spool):
    m = ctx.manager
    m.mode = "real"
    a = [("PLA", "161616"), ("PLA", "F5F5F5"), ("PLA", "FF6A13"), ("PLA", "1E5BD8")]
    b = [("PETG", "2FA84F"), ("PETG", "D81E1E"), ("PLA", "F2C80F"), ("PLA", "8A2BE2")]
    ids = [make_spool(t, "#" + c) for t, c in a + b]

    def push(units):
        m.ingest({"print": {"command": "push_status", "gcode_state": "IDLE", "ams": _ams(units)}})

    push([(0, "1", a), (1, "1", b)])
    push([(0, "1", a)])  # 2. AMS söküldü
    assert [u["id"] for u in m.snapshot()["ams"]["units"]] == [0]
    with ctx.session() as s:
        assert s.query(AmsSlot).filter(AmsSlot.ams_id == 1, AmsSlot.spool_id.isnot(None)).count() == 0
    push([(0, "1", a), (1, "1", b)])  # aynı makaralarla geri takıldı
    units = {u["id"]: u for u in m.snapshot()["ams"]["units"]}
    assert [s["spool"]["id"] for s in units[1]["slots"]] == ids[4:]


def test_swapping_two_spools_keeps_both_matched(ctx, make_spool):
    m = ctx.manager
    m.mode = "real"
    trays = [("PLA", "161616"), ("PLA", "F5F5F5"), ("PLA", "FF6A13"), ("PLA", "1E5BD8")]
    ids = [make_spool(t, "#" + c) for t, c in trays]
    m.ingest({"print": {"command": "push_status", "gcode_state": "IDLE", "ams": _ams([(0, "1", trays)])}})
    swapped = [trays[2], trays[1], trays[0], trays[3]]
    m.ingest({"print": {"command": "push_status", "gcode_state": "IDLE", "ams": _ams([(0, "1", swapped)])}})
    slots = m.snapshot()["ams"]["units"][0]["slots"]
    assert [(s["match_status"], s["spool"]["id"]) for s in slots] == [
        ("matched", ids[2]), ("matched", ids[1]), ("matched", ids[0]), ("matched", ids[3])]
