"""Çok renkli baskı: 4 AMS + 1 Harici Makara (5 renk) takibi.

- .3mf'ten tüm filamentlerin (filament_id, type, color, used_g, used_m) çıkarılması
- `ams_mapping` / `ams_mapping2` ile her filamentin fiziksel slota (harici makara dahil) eşlenmesi
- `ams_mapping` yokken materyal + en yakın renk ile (çakışmasız) eşleştirme
- FINISH'te her makaradan kendi gramajı, FAILED'da orantılı düşüm
- 5 renkten biri eşleşmezse yalnızca o satırın "Atanmamış" kalması ve tek tıkla atanması
- Simülasyon: 5 renkli örnek baskının uçtan uca akışı
"""
from __future__ import annotations

import io
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import AmsSlot, PrintJob, Spool
from app.services import ams as ams_service
from app.services import jobs as job_service
from app.services import settings_service
from app.services.print_tracker import PrintTracker, _ams_mapping
from app.services.threemf_builder import FilamentSpec, build_3mf
from app.services.threemf_parser import parse_3mf
from tests.conftest import _config

# 4 AMS slotu + harici makara (vt_tray): yazıcı ekranında görünen tür / renk
TRAYS5 = [
    (0, 0, "PLA", "#161616"),
    (0, 1, "PLA", "#F5F5F5"),
    (0, 2, "PLA", "#FF6A13"),
    (0, 3, "PETG", "#1C1C1C"),
    (255, 0, "PETG", "#FF7A1A"),
]

# .3mf içindeki 5 filament (gramajlar model + flush + temizleme kulesi toplamı)
FIVE = [
    FilamentSpec(type="PLA", color="#000000", used_g=12.4),
    FilamentSpec(type="PLA", color="#FFFFFF", used_g=8.1),
    FilamentSpec(type="PLA", color="#FF6A13", used_g=6.3),
    FilamentSpec(type="PETG", color="#000000", used_g=4.7),
    FilamentSpec(type="PETG", color="#FF7A1A", used_g=5.2),
]
EXPECTED_SLOTS = ["A1", "A2", "A3", "A4", "Harici"]
MAPPING = [0, 1, 2, 3, 254]
AMS_UNITS = {"ams": [{"id": "0", "tray": [{"id": str(i)} for i in range(4)]}]}


def rep(state, pct=None, tray=None, layer=None, name="Renkli Vazo", **extra):
    d = {"gcode_state": state, "subtask_name": name, "gcode_file": "/data/Metadata/plate_1.gcode"}
    if pct is not None:
        d["mc_percent"] = pct
    d["ams"] = {**AMS_UNITS, **({"tray_now": str(tray)} if tray is not None else {})}
    if layer is not None:
        d["layer_num"] = layer
    d.update(extra)
    return d


@pytest.fixture
def inventory(ctx, make_spool):
    ids = {
        "pla_black": make_spool("PLA", "#161616", color_name="Siyah"),
        "pla_white": make_spool("PLA", "#F5F5F5", color_name="Beyaz"),
        "pla_orange": make_spool("PLA", "#FF6A13", color_name="Turuncu"),
        "petg_black": make_spool("PETG", "#1C1C1C", color_name="Siyah"),
        "petg_orange": make_spool("PETG", "#FF7A1A", color_name="Turuncu"),
    }
    with ctx.session() as s:
        ams_service.sync_trays(s, TRAYS5, tolerance=20)
    return ids


ORDER = ["pla_black", "pla_white", "pla_orange", "petg_black", "petg_orange"]


def _remaining(ctx, spool_id) -> float:
    with ctx.session() as s:
        return s.get(Spool, spool_id).remaining_g


def _job(ctx, job_id=None) -> PrintJob:
    with ctx.session() as s:
        job = s.get(PrintJob, job_id) if job_id else s.query(PrintJob).order_by(PrintJob.id.desc()).first()
        _ = [f.color_name for f in job.filaments]  # ilişkileri oturum kapanmadan yükle
        s.expunge_all()
        return job


def _tracker(ctx, blob):
    def attach(job_id, data):
        with ctx.session() as s:
            job_service.attach_project(
                s, s.get(PrintJob, job_id), parse_3mf(blob), ctx.config.thumbnails_dir,
                settings_service.effective(s, ctx.config),
            )

    return PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)


def _print_5_colors(ctx, blob, mapping=MAPPING, fail_at=None, mapping_key="ams_mapping"):
    """Gerçek yazıcı akışı: RUNNING (ams_mapping ile) -> renk değişimleri -> FINISH / FAILED."""
    t = _tracker(ctx, blob)
    t.process(rep("RUNNING", 1, tray=0, layer=1, **{mapping_key: mapping}))
    t.bind_ams()  # printer_manager 3MF indirildikten sonra bunu yapar
    for pct, tray in ((20, 1), (35, 2), (50, 3), (65, 254)):
        if fail_at is not None and pct > fail_at:
            break
        t.process(rep("RUNNING", pct, tray=tray, layer=pct))
    if fail_at is not None:
        t.process(rep("RUNNING", fail_at, layer=fail_at))
        t.process(rep("FAILED", fail_at))
    else:
        t.process(rep("RUNNING", 99, layer=200))
        t.process(rep("FINISH", 100))
    return _job(ctx)


# ------------------------------------------------------------------ .3mf ayrıştırma

SLICE_INFO_5 = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <plate>
    <metadata key="index" value="1"/>
    <metadata key="prediction" value="7260"/>
    <metadata key="weight" value="36.70"/>
    <filament id="1" tray_info_idx="GFA00" type="PLA" color="#000000" used_m="4.12" used_g="12.40" />
    <filament id="2" tray_info_idx="GFA00" type="PLA" color="#FFFFFF" used_m="2.69" used_g="8.10" />
    <filament id="3" tray_info_idx="GFA00" type="PLA" color="#FF6A13FF" used_m="2.10" used_g="6.30" />
    <filament id="4" tray_info_idx="GFG99" type="PETG" color="#000000" used_m="1.50" used_g="4.70" />
    <filament id="7" tray_info_idx="GFG99" type="PETG" color="#ff7a1a" used_m="1.66" used_g="5.20" />
    <filament id="6" tray_info_idx="GFL99" type="PLA" color="#00AE42" used_m="0.00" used_g="0.00" />
  </plate>
</config>
"""


def _zip(slice_info: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Metadata/slice_info.config", slice_info)
    return buf.getvalue()


def test_parse_lists_all_five_filaments_with_ids_and_totals():
    parsed = parse_3mf(_zip(SLICE_INFO_5), source_name="Renkli Vazo.gcode.3mf")
    assert parsed.is_multicolor
    assert parsed.filament_list() == [
        {"filament_id": 1, "type": "PLA", "color": "#000000", "used_g": 12.4, "used_m": 4.12},
        {"filament_id": 2, "type": "PLA", "color": "#FFFFFF", "used_g": 8.1, "used_m": 2.69},
        {"filament_id": 3, "type": "PLA", "color": "#FF6A13", "used_g": 6.3, "used_m": 2.1},
        {"filament_id": 4, "type": "PETG", "color": "#000000", "used_g": 4.7, "used_m": 1.5},
        # proje filamenti 7 (ardışık değil) -> ams_mapping[6]; kullanılmayan 6 numara atlanır
        {"filament_id": 7, "type": "PETG", "color": "#FF7A1A", "used_g": 5.2, "used_m": 1.66},
    ]
    assert parsed.total_g == pytest.approx(36.7)
    assert parsed.weight_g == pytest.approx(36.7)


def test_builder_round_trip_with_five_colors():
    blob = build_3mf("Beş Renk", FIVE, prediction_s=5400)
    parsed = parse_3mf(blob)
    assert [(f.filament_id, f.type, f.color, f.used_g) for f in parsed.filaments] == [
        (i + 1, f.type, f.color, f.used_g) for i, f in enumerate(FIVE)
    ]
    assert parsed.thumbnail_png  # 5 renkli önizleme üretildi


# ------------------------------------------------------------------ ams_mapping çözümleme


def test_ams_mapping_codes_including_external_and_mapping2():
    assert _ams_mapping({"ams": AMS_UNITS, "ams_mapping": [0, 1, 2, 3, 254]}) == [
        (0, 0), (0, 1), (0, 2), (0, 3), (255, 0)
    ]
    # -1 / 255 (AMS varken) = eşlenmemiş filament
    assert _ams_mapping({"ams": AMS_UNITS, "ams_mapping": [5, -1, 255]}) == [(1, 1), None, None]
    # Çift nozul (ams_mapping2) öncelikli; eşlenmemiş işareti {"ams_id": 255, "slot_id": 255}
    data = {
        "ams": AMS_UNITS,
        "ams_mapping": [0, 1, 2],
        "ams_mapping2": [
            {"ams_id": 0, "slot_id": 3},
            {"ams_id": 255, "slot_id": 255},
            {"ams_id": 254, "slot_id": 0},
        ],
    }
    assert _ams_mapping(data) == [(0, 3), (0, 1), (255, 0)]
    assert job_service.tray_key({"ams_id": 255, "slot_id": 1}) == (255, 1)  # ikinci harici makara


def test_debug_endpoint_shows_dual_nozzle_fields(client):
    """X2D doğrulaması için teşhis ekranı çift nozul alanlarını (vir_slot, ams_mapping2) gösterir."""
    mgr = client.app.state.ctx.manager
    vir = [{"id": "254", "tray_type": "PLA", "tray_color": "161616FF"}, {"id": "255", "tray_type": "PETG", "tray_color": "FF7A1AFF"}]
    mgr.ingest({"print": {"command": "project_file", "subtask_name": "X", "ams_mapping2": [{"ams_id": 254, "slot_id": 0}]}})
    mgr.ingest({"print": {"command": "push_status", "gcode_state": "IDLE", "vir_slot": vir}})
    m = client.get("/api/debug/printer").json()["mqtt"]
    assert m["vir_slot"] == vir
    assert m["ams_mapping2"] == [{"ams_id": 254, "slot_id": 0}]
    ext = client.get("/api/ams").json()["externals"]
    assert [(e["label"], e["tray_type"]) for e in ext] == [("Harici", "PLA"), ("Harici 2", "PETG")]


def test_extract_trays_reads_vt_tray_and_dual_nozzle_vir_slot():
    data = {
        "ams": {"ams": [{"id": "0", "tray": [{"id": "0", "tray_type": "PLA", "tray_color": "161616FF"}]}]},
        "vt_tray": {"id": "254", "tray_type": "PETG", "tray_color": "FF7A1AFF"},
        "vir_slot": [
            {"id": "254", "tray_type": "PETG", "tray_color": "FF7A1AFF"},
            {"id": "255", "tray_type": "TPU", "tray_color": "F5F5F5FF"},
        ],
    }
    assert ams_service.extract_trays(data) == [
        (0, 0, "PLA", "#161616"),
        (255, 0, "PETG", "#FF7A1A"),
        (255, 1, "TPU", "#F5F5F5"),
    ]
    assert AmsSlot(ams_id=255, tray_id=0).label == "Harici"
    assert AmsSlot(ams_id=255, tray_id=1).label == "Harici 2"


# ------------------------------------------------------------------ 5 renk: ayrı ayrı düşüm


def test_finish_deducts_each_of_five_spools_separately(ctx, inventory):
    job = _print_5_colors(ctx, build_3mf("Renkli Vazo", FIVE))
    assert job.status == "finished"
    assert [f.ams_slot for f in job.filaments] == EXPECTED_SLOTS
    assert [f.spool_id for f in job.filaments] == [inventory[k] for k in ORDER]
    assert {f.match_source for f in job.filaments} == {"ams_mapping"}
    for key, spec in zip(ORDER, FIVE):
        assert _remaining(ctx, inventory[key]) == pytest.approx(1000.0 - spec.used_g)
    assert [f.deducted_g for f in job.filaments] == [pytest.approx(s.used_g) for s in FIVE]
    assert job.total_used_g == pytest.approx(36.7)
    assert job.needs_assignment is False
    assert [f.color_name for f in job.filaments] == ["Siyah", "Beyaz", "Turuncu", "Siyah", "Turuncu"]


def test_failed_deducts_proportionally_from_every_spool(ctx, inventory):
    job = _print_5_colors(ctx, build_3mf("Renkli Vazo", FIVE), fail_at=40)
    assert (job.status, job.progress) == ("failed", 40.0)
    for key, spec, f in zip(ORDER, FIVE, job.filaments):
        assert f.used_g == pytest.approx(round(spec.used_g * 0.4, 2))
        assert _remaining(ctx, inventory[key]) == pytest.approx(1000.0 - round(spec.used_g * 0.4, 2))
    assert job.needs_assignment is False


def test_printer_mapping_wins_over_color_and_handles_sparse_filament_ids(ctx, inventory):
    """Proje filamenti 7 -> ams_mapping[6] = 254 (harici). Renk benzemese de yazıcının eşlemesi esastır."""
    specs = [
        FilamentSpec(type="PLA", color="#000000", used_g=10.0, filament_id=1),
        FilamentSpec(type="PETG", color="#00AE42", used_g=3.0, filament_id=7),  # yeşil, ama haricide turuncu var
    ]
    mapping = [0, -1, -1, -1, -1, -1, 254]
    job = _print_5_colors(ctx, build_3mf("Seyrek", specs), mapping=mapping)
    assert [(f.filament_index, f.ams_slot, f.spool_id) for f in job.filaments] == [
        (1, "A1", inventory["pla_black"]), (7, "Harici", inventory["petg_orange"])
    ]
    assert _remaining(ctx, inventory["petg_orange"]) == pytest.approx(997.0)


def test_ams_mapping2_dict_format(ctx, inventory):
    mapping2 = [{"ams_id": 0, "slot_id": i} for i in range(4)] + [{"ams_id": 254, "slot_id": 0}]
    job = _print_5_colors(ctx, build_3mf("Renkli Vazo", FIVE), mapping=mapping2, mapping_key="ams_mapping2")
    assert [f.ams_slot for f in job.filaments] == EXPECTED_SLOTS
    assert job.needs_assignment is False


def test_external_without_printer_info_uses_manually_bound_spool(ctx, inventory):
    """Harici makara yazıcı ekranında seçilmemiş (vt_tray boş) ama kullanıcı makarayı elle bağlamış."""
    with ctx.session() as s:
        ext = s.query(AmsSlot).filter(AmsSlot.ams_id == 255).one()
        ext.tray_type, ext.tray_color = "", ""
        ams_service.assign_slot(s, ext, inventory["petg_orange"])
    job = _print_5_colors(ctx, build_3mf("Renkli Vazo", FIVE))
    assert job.filaments[4].ams_slot == "Harici"
    assert job.filaments[4].spool_id == inventory["petg_orange"]
    assert _remaining(ctx, inventory["petg_orange"]) == pytest.approx(994.8)


# ------------------------------------------------------------------ kısmi atanmamış


def test_four_of_five_matched_one_unassigned_then_one_click_assign(client):
    ctx = client.app.state.ctx
    spools = {}
    for key, (mat, color, name) in {
        "pla_black": ("PLA", "#161616", "Siyah"), "pla_white": ("PLA", "#F5F5F5", "Beyaz"),
        "pla_orange": ("PLA", "#FF6A13", "Turuncu"), "petg_black": ("PETG", "#1C1C1C", "Siyah"),
    }.items():
        spools[key] = client.post("/api/spools", json={
            "material": mat, "color_hex": color, "color_name": name, "price_per_kg": 1000,
        }).json()["id"]
    with ctx.session() as s:  # harici makarada Turuncu PETG var ama envanterde yok -> eşleşme yok
        ams_service.sync_trays(s, TRAYS5, tolerance=20)
        assert s.query(AmsSlot).filter(AmsSlot.ams_id == 255).one().match_status == "nomatch"

    job = _print_5_colors(ctx, build_3mf("Renkli Vazo", FIVE))
    assert job.needs_assignment is True
    assigned, missing = job.filaments[:4], job.filaments[4]
    assert all(f.spool_id and f.deducted_g for f in assigned)  # eşleşen 4 makaradan düşüldü
    for key, spec in zip(ORDER[:4], FIVE[:4]):
        assert _remaining(ctx, spools[key]) == pytest.approx(1000.0 - spec.used_g)
    assert (missing.ams_slot, missing.spool_id, missing.deducted_g) == ("Harici", None, 0.0)
    assert missing.is_unassigned and missing.used_g == pytest.approx(5.2)  # gramaj kaybolmadı

    body = client.get(f"/api/jobs/{job.id}").json()
    assert [f["is_unassigned"] for f in body["filaments"]] == [False] * 4 + [True]
    assert body["filaments"][4]["is_external"] is True
    assert [j["id"] for j in client.get("/api/jobs/unassigned").json()] == [job.id]

    # kullanıcı turuncu PETG'yi envantere ekler; öneri olarak gelir ve tek tıkla atanır
    new_id = client.post("/api/spools", json={
        "material": "PETG", "color_hex": "#FF7A1A", "color_name": "Turuncu", "price_per_kg": 900,
    }).json()["id"]
    sugg = client.get(f"/api/jobs/{job.id}/suggestions").json()[str(missing.id)]
    assert sugg[0]["spool_id"] == new_id and sugg[0]["recommended"]

    r = client.post(f"/api/jobs/{job.id}/filaments/{missing.id}/assign", json={"spool_id": new_id})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["needs_assignment"] is False
    row = out["filaments"][4]
    assert (row["spool_id"], row["deducted_g"], row["match_source"]) == (new_id, pytest.approx(5.2), "manual")
    assert row["cost"] == pytest.approx(4.68)
    assert _remaining(ctx, new_id) == pytest.approx(994.8)
    # diğer satırlara dokunulmadı (çift düşüm yok)
    for key, spec in zip(ORDER[:4], FIVE[:4]):
        assert _remaining(ctx, spools[key]) == pytest.approx(1000.0 - spec.used_g)
    assert client.get("/api/jobs/unassigned").json() == []

    # sonradan başka makaraya taşımak eskisini iade eder
    r = client.post(f"/api/jobs/{job.id}/filaments/{missing.id}/assign", json={"spool_id": spools["petg_black"]})
    assert _remaining(ctx, new_id) == pytest.approx(1000.0)
    assert _remaining(ctx, spools["petg_black"]) == pytest.approx(1000.0 - 4.7 - 5.2)
    assert client.post(f"/api/jobs/{job.id}/filaments/999999/assign", json={"spool_id": new_id}).status_code == 404


# ------------------------------------------------------------------ ams_mapping yok: renk eşleştirme


def test_upload_without_mapping_matches_each_color_to_ams_and_external(client):
    ctx = client.app.state.ctx
    ids = []
    for mat, color in [("PLA", "#161616"), ("PLA", "#F5F5F5"), ("PLA", "#FF6A13"), ("PETG", "#1C1C1C"), ("PETG", "#FF7A1A")]:
        ids.append(client.post("/api/spools", json={"material": mat, "color_hex": color}).json()["id"])
    with ctx.session() as s:
        ams_service.sync_trays(s, TRAYS5, tolerance=20)

    blob = build_3mf("Elle Yüklenen", FIVE)
    r = client.post("/api/upload", files={"file": ("vazo.gcode.3mf", blob, "application/octet-stream")})
    assert r.status_code == 201, r.text
    job = r.json()
    assert [f["ams_slot"] for f in job["filaments"]] == EXPECTED_SLOTS
    assert [f["spool_id"] for f in job["filaments"]] == ids
    assert {f["match_source"] for f in job["filaments"]} == {"color"}
    assert job["needs_assignment"] is False
    spools = {s["id"]: s["remaining_g"] for s in client.get("/api/spools?status=all").json()}
    assert [spools[i] for i in ids] == [pytest.approx(1000.0 - f.used_g) for f in FIVE]


def test_color_resolution_prefers_free_slot_but_shares_identical_colors(ctx):
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PLA", "#000000"), (0, 1, "PLA", "#1A1A1A")], tolerance=20)
        # iki yakın siyah: biri A1'i aldı, diğeri boşta kalan yakın A2'ye gider
        res = job_service.resolve_filaments(s, [("PLA", "#000000"), ("PLA", "#0A0A0A")], tolerance=20)
        assert [r.slot_label for r in res] == ["A1", "A2"]

    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 1, "PLA", "#8E9089")], tolerance=20)
        # aynı renk projede iki kez: gri slot çok uzak -> ikisi de A1'i paylaşır
        res = job_service.resolve_filaments(s, [("PLA", "#000000"), ("PLA", "#000000")], tolerance=100)
        assert [r.slot_label for r in res] == ["A1", "A1"]


# ------------------------------------------------------------------ harici makara kartı (API)


def test_external_card_is_always_available_and_bindable(client):
    ams = client.get("/api/ams").json()
    assert ams["external"]["label"] == "Harici" and ams["external"]["is_external"] is True
    assert ams["external"]["tray_type"] == "" and ams["external"]["spool"] is None

    sp = client.post("/api/spools", json={"material": "PETG", "color_hex": "#FF7A1A"}).json()
    r = client.post("/api/ams/255/0/assign", json={"spool_id": sp["id"]})
    assert r.status_code == 200, r.text
    ext = r.json()["external"]
    assert ext["spool"]["id"] == sp["id"] and ext["match_status"] == "manual"
    assert client.post("/api/ams/255/7/assign", json={"spool_id": sp["id"]}).status_code == 404

    # yazıcı ekranından aynı materyal/renk seçilince akıllı eşleştirme haricide de çalışır
    mgr = client.app.state.ctx.manager
    client.post("/api/ams/255/0/assign", json={"spool_id": None})
    mgr.ingest({"print": {"command": "push_status", "vt_tray": {"id": "254", "tray_type": "PETG", "tray_color": "FF7A1AFF"}}})
    ext = client.get("/api/ams").json()["external"]
    assert ext["match_status"] == "matched" and ext["spool"]["id"] == sp["id"]


# ------------------------------------------------------------------ simülasyon: uçtan uca


def _wait(predicate, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.15)
    return None


def test_simulated_five_color_print_end_to_end(tmp_path):
    """Simülatör: 5 filamentli .3mf -> project_file(ams_mapping) -> canlı takip -> FINISH -> 5 ayrı düşüm."""
    app = create_app(_config(tmp_path, seed_sample_data=True, start_services=True))
    with TestClient(app) as c:
        mgr = app.state.ctx.manager
        sim = mgr.simulator
        assert _wait(lambda: c.get("/api/ams").json()["units"])
        before = {s["id"]: s["remaining_g"] for s in c.get("/api/spools?status=all").json()}

        sim._prepare_seconds = 0.2
        info = sim.start_multicolor_print(run_seconds=2.0)
        assert info["ams_mapping"] == [0, 1, 2, 3, 254] and len(info["filaments"]) == 5

        ext = _wait(lambda: (c.get("/api/ams").json()["external"] or {}).get("spool"), timeout=5)
        assert ext and ext["material"] == "PLA" and ext["color_name"] == "Mavi"

        live = _wait(lambda: (c.get("/api/status").json().get("active_job") or {}).get("filaments"), timeout=5)
        assert live and len(live) == 5

        def finished():
            jobs = c.get("/api/jobs?status=finished").json()
            return next((j for j in jobs if j["name"] == info["name"] and len(j["filaments"]) == 5), None)

        job = _wait(finished)
        assert job is not None, "5 renkli simülasyon baskısı tamamlanmadı"
        rows = job["filaments"]
        assert [f["ams_slot"] for f in rows] == EXPECTED_SLOTS
        assert {f["match_source"] for f in rows} == {"ams_mapping"}
        assert job["needs_assignment"] is False
        assert len({f["spool_id"] for f in rows}) == 5  # 5 farklı makara
        assert [f["used_g"] for f in rows] == [pytest.approx(f["used_g"]) for f in info["filaments"]]

        after = {s["id"]: s["remaining_g"] for s in c.get("/api/spools?status=all").json()}
        for f in rows:
            assert before[f["spool_id"]] - after[f["spool_id"]] == pytest.approx(f["deducted_g"], abs=0.01)
            assert f["deducted_g"] == pytest.approx(f["used_g"])
        assert job["thumbnail"]

        # Kontrol paneli butonunun endpoint'i
        r = c.post("/api/sim/start-multicolor")
        assert r.status_code == 200 and r.json()["job"]["ams_mapping"] == [0, 1, 2, 3, 254]
        assert c.post("/api/sim/start-multicolor").status_code == 409  # zaten basıyor


def test_mapped_slot_without_spool_never_falls_back_to_similar_color(ctx, make_spool):
    """Yazıcı siyahı A2'ye eşledi ama A2'de bağlı makara yok; A1'deki siyah PLA'dan DÜŞÜLMEMELİ."""
    black = make_spool("PLA", "#161616", color_name="Siyah")
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PLA", "#161616"), (0, 1, "PLA", "#00AE42")], tolerance=20)
        assert s.query(AmsSlot).filter(AmsSlot.tray_id == 1).one().match_status == "nomatch"
    blob = build_3mf("Tek", [FilamentSpec(type="PLA", color="#000000", used_g=10.0)])
    job = _print_5_colors(ctx, blob, mapping=[1])
    f = job.filaments[0]
    assert (f.ams_slot, f.spool_id, f.match_source) == ("A2", None, "ams_mapping")
    assert job.needs_assignment is True
    assert _remaining(ctx, black) == 1000.0
