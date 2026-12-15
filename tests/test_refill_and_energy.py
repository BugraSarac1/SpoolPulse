"""SpoolPulse 1.2: AMS tekillik kuralı, Auto-Refill bölüştürmesi, projeye baskı ekleme ve
model bazlı elektrik referansı."""
from __future__ import annotations

import pytest

from app.models import AmsSlot, JobFilament, PrintJob, Spool
from app.services import ams as ams_service
from app.services import energy
from app.services import jobs as job_service
from app.services import settings_service
from app.services.print_tracker import PrintTracker
from app.services.printer_models import DEFAULT_AVG_WATTS, MODELS, get_model
from app.services.threemf_builder import FilamentSpec, build_3mf
from app.services.threemf_parser import parse_3mf

BLACK = "#161616"


def _slots(ctx):
    with ctx.session() as s:
        out = {sl.label: (sl.spool_id, sl.match_status) for sl in s.query(AmsSlot).all()}
        return out


def _spool(ctx, spool_id) -> Spool:
    with ctx.session() as s:
        sp = s.get(Spool, spool_id)
        s.expunge(sp)
        return sp


def _job(ctx) -> PrintJob:
    with ctx.session() as s:
        job = s.query(PrintJob).order_by(PrintJob.id.desc()).first()
        _ = job.filaments, job.projects
        s.expunge_all()
        return job


# ====================================================================== AMS tekillik


def test_one_spool_never_matches_two_slots(ctx, make_spool):
    """Aynı renk iki slot, envanterde tek makara: biri bağlanır, diğeri 'Yeni Makara (Eşleşmedi)'."""
    only = make_spool("PLA", BLACK, remaining=500.0)
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PLA", BLACK), (0, 1, "PLA", BLACK)], tolerance=20)
    slots = _slots(ctx)
    assert slots["A1"] == (only, "matched")
    assert slots["A2"] == (None, ams_service.STATUS_NEW_SPOOL)


def test_external_slot_does_not_clone_ams_spool(ctx, make_spool):
    """Gerçek hata: aynı makara hem A1'de hem Harici 2'de görünüyordu."""
    only = make_spool("PLA", BLACK, remaining=418.0)
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PLA", BLACK), (255, 1, "PLA", BLACK)], tolerance=20)
    slots = _slots(ctx)
    assert slots["A1"] == (only, "matched")
    assert slots["Harici 2"] == (None, ams_service.STATUS_NEW_SPOOL)
    bound = [sid for sid, _ in slots.values() if sid is not None]
    assert len(bound) == len(set(bound))


def test_existing_duplicate_binding_is_resolved_on_next_sync(ctx, make_spool):
    """Eski sürümden kalan klon: senkronda tekilleşir, AMS slotu makarayı tutar, makara silinmez."""
    only = make_spool("PLA", BLACK, remaining=418.0)
    with ctx.session() as s:
        s.add_all([
            AmsSlot(ams_id=0, tray_id=0, tray_type="PLA", tray_color=BLACK, spool_id=only, match_status="matched"),
            AmsSlot(ams_id=255, tray_id=1, tray_type="PLA", tray_color=BLACK, spool_id=only, match_status="matched"),
        ])
    with ctx.session() as s:
        changed = ams_service.sync_trays(s, [(0, 0, "PLA", BLACK), (255, 1, "PLA", BLACK)], tolerance=20)
        assert [c.label for c in changed] == ["Harici 2"]
    slots = _slots(ctx)
    assert slots["A1"] == (only, "matched")
    assert slots["Harici 2"] == (None, ams_service.STATUS_NEW_SPOOL)
    assert _spool(ctx, only).remaining_g == 418.0


def test_free_shelf_spool_is_chosen_over_bound_one(ctx, make_spool):
    a = make_spool("PLA", BLACK, remaining=400.0)
    b = make_spool("PLA", BLACK, remaining=900.0)
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PLA", BLACK)], tolerance=20)
        ams_service.assign_slot(s, s.query(AmsSlot).one(), a)
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PLA", BLACK), (0, 1, "PLA", BLACK)], tolerance=20)
    assert _slots(ctx)["A2"] == (b, "matched")


def test_finished_spool_is_not_matched(ctx, make_spool):
    make_spool("PLA", BLACK, remaining=0.0)
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PLA", BLACK)], tolerance=20)
    assert _slots(ctx)["A1"] == (None, ams_service.STATUS_NEW_SPOOL)


def test_no_inventory_at_all_is_plain_nomatch(ctx):
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PETG", "#00FF00")], tolerance=20)
    assert _slots(ctx)["A1"] == (None, "nomatch")


def test_manual_assign_moves_spool_and_marks_old_slot_new_spool(ctx, make_spool):
    only = make_spool("PLA", BLACK, remaining=500.0)
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PLA", BLACK), (0, 1, "PLA", BLACK)], tolerance=20)
        a2 = s.query(AmsSlot).filter(AmsSlot.tray_id == 1).one()
        ams_service.assign_slot(s, a2, only)
    slots = _slots(ctx)
    assert slots["A2"] == (only, "manual")
    assert slots["A1"] == (None, ams_service.STATUS_NEW_SPOOL)


def test_new_spool_button_creates_and_binds_spool(client):
    with client.app.state.ctx.session() as s:
        ams_service.sync_trays(s, [(0, 2, "PETG", "#3366CC")], tolerance=20)
    r = client.post("/api/ams/0/2/new-spool")
    assert r.status_code == 200, r.text
    body = r.json()
    spools = client.get("/api/spools").json()
    new = next(sp for sp in spools if sp["id"] == body["spool_id"])
    assert (new["material"], new["color_hex"], new["remaining_g"], new["initial_weight_g"]) == ("PETG", "#3366CC", 1000.0, 1000.0)
    with client.app.state.ctx.session() as s:
        slot = s.query(AmsSlot).filter(AmsSlot.ams_id == 0, AmsSlot.tray_id == 2).one()
        assert (slot.spool_id, slot.match_status) == (body["spool_id"], "manual")
    # boş slotta makara oluşturulamaz
    with client.app.state.ctx.session() as s:
        ams_service.sync_trays(s, [(0, 3, "", "")], tolerance=20)
    assert client.post("/api/ams/0/3/new-spool").status_code == 409
    assert client.post("/api/ams/3/3/new-spool").status_code == 404


# ====================================================================== Auto-Refill

AMS_UNITS = {"ams": [{"id": "0", "tray": [{"id": str(i)} for i in range(4)]}]}


def rep(state, pct=None, tray=None, layer=None, **extra):
    d = {"gcode_state": state, "subtask_name": "Vazo", "gcode_file": "/data/Metadata/plate_1.gcode"}
    if pct is not None:
        d["mc_percent"] = pct
    if tray is not None:
        d["ams"] = {**AMS_UNITS, "tray_now": str(tray)}
    if layer is not None:
        d["layer_num"] = layer
    d.update(extra)
    return d


@pytest.fixture
def refill_setup(ctx, make_spool):
    """A1: 100 g kalmış siyah PLA (750/kg), A2: dolu siyah PLA yedek (1000/kg). Baskı 250 g."""
    first = make_spool("PLA", BLACK, remaining=100.0, price=750.0, color_name="Siyah")
    backup = make_spool("PLA", BLACK, remaining=1000.0, price=1000.0, color_name="Siyah")
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PLA", BLACK), (0, 1, "PLA", BLACK)], tolerance=20)
        slots = {sl.label: sl for sl in s.query(AmsSlot).all()}
        ams_service.assign_slot(s, slots["A1"], first)
        ams_service.assign_slot(s, slots["A2"], backup)
    blob = build_3mf("Vazo", [FilamentSpec(type="PLA", color=BLACK, used_g=250.0, used_m=83.8)])

    def attach(job_id, data):
        with ctx.session() as s:
            job_service.attach_project(s, s.get(PrintJob, job_id), parse_3mf(blob), ctx.config.thumbnails_dir,
                                       settings_service.effective(s, ctx.config))

    return first, backup, attach


def _rows(job):
    return sorted(((f.spool_id, f.used_g, f.deducted_g, f.cost, f.refill_from) for f in job.filaments), key=lambda r: r[4])


def test_auto_refill_live_switch_splits_100_plus_150(ctx, refill_setup):
    first, backup, attach = refill_setup
    t = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    t.process(rep("RUNNING", 1, tray=0, layer=1, ams_mapping=[0]))
    t.bind_ams()
    t.process(rep("RUNNING", 30, tray=0, layer=40))
    events = t.process(rep("RUNNING", 40, tray=1, layer=55))  # A1 bitti -> AMS A2'ye geçti
    assert "job_refill" in events
    running = _job(ctx)
    assert running.auto_refill
    assert running.refills[0]["from"] == "A1" and running.refills[0]["to"] == "A2"
    assert running.refills[0]["pct"] == 40.0 and running.refills[0]["to_spool"] == backup
    t.process(rep("RUNNING", 80, tray=1, layer=90))
    t.process(rep("FINISH", 100))

    job = _job(ctx)
    assert job.status == "finished" and job.auto_refill
    assert _rows(job) == [
        (first, 100.0, 100.0, 75.0, ""),       # 100 g × 750/kg
        (backup, 150.0, 150.0, 150.0, "A1"),   # 150 g × 1000/kg
    ]
    assert sum(f.used_g for f in job.filaments) == 250.0
    assert job.filament_cost == 225.0
    a, b = _spool(ctx, first), _spool(ctx, backup)
    assert (a.remaining_g, a.status) == (0.0, "empty")
    assert (b.remaining_g, b.status) == (850.0, "active")
    assert job.needs_assignment is False
    # biten makara artık slotta değil
    assert _slots(ctx)["A1"][0] is None


def test_auto_refill_without_live_switch_uses_same_ams_spool(ctx, refill_setup):
    """Geçiş görülmedi (ör. uygulama kapalıydı): ilk makara yetmiyor -> aynı AMS'teki aynı renk makara."""
    first, backup, attach = refill_setup
    t = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    t.process(rep("RUNNING", 1, tray=0, layer=1, ams_mapping=[0]))
    t.bind_ams()
    t.process(rep("FINISH", 100))
    job = _job(ctx)
    assert _rows(job) == [(first, 100.0, 100.0, 75.0, ""), (backup, 150.0, 150.0, 150.0, "A1")]
    assert _spool(ctx, first).status == "empty"
    assert _spool(ctx, backup).remaining_g == 850.0


def test_no_live_switch_and_backup_only_in_other_ams_is_not_used(ctx, make_spool):
    """Yedek makara başka AMS ünitesindeyse (B1) yazıcı ona geçemez: bölüştürme yapılmaz."""
    first = make_spool("PLA", BLACK, remaining=100.0, price=750.0)
    other = make_spool("PLA", BLACK, remaining=1000.0, price=1000.0)
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PLA", BLACK), (1, 0, "PLA", BLACK)], tolerance=20)
        slots = {sl.label: sl for sl in s.query(AmsSlot).all()}
        ams_service.assign_slot(s, slots["A1"], first)
        ams_service.assign_slot(s, slots["B1"], other)
    blob = build_3mf("Vazo", [FilamentSpec(type="PLA", color=BLACK, used_g=250.0)])

    def attach(job_id, data):
        with ctx.session() as s:
            job_service.attach_project(s, s.get(PrintJob, job_id), parse_3mf(blob), ctx.config.thumbnails_dir,
                                       settings_service.effective(s, ctx.config))

    t = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    t.process(rep("RUNNING", 1, tray=0, layer=1, ams_mapping=[0]))
    t.bind_ams()
    t.process(rep("FINISH", 100))
    job = _job(ctx)
    assert not job.auto_refill and len(job.filaments) == 1
    assert _spool(ctx, other).remaining_g == 1000.0


def test_enough_filament_is_not_split(ctx, make_spool, refill_setup):
    first, backup, attach = refill_setup
    with ctx.session() as s:
        s.get(Spool, first).remaining_g = 600.0
    t = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    t.process(rep("RUNNING", 1, tray=0, layer=1, ams_mapping=[0]))
    t.bind_ams()
    t.process(rep("FINISH", 100))
    job = _job(ctx)
    assert not job.auto_refill
    assert _rows(job) == [(first, 250.0, 250.0, 187.5, "")]
    assert _spool(ctx, first).remaining_g == 350.0
    assert _spool(ctx, backup).remaining_g == 1000.0


def test_live_switch_with_overestimated_stock_splits_by_percent(ctx, refill_setup):
    """Envanter 600 g diyordu ama AMS %40'ta yedeğe geçti: makara fiziksel olarak bitti.
    250 g × %40 = 100 g ilk makaradan, 150 g yedekten; ilk makara 0 g / Bitti."""
    first, backup, attach = refill_setup
    with ctx.session() as s:
        s.get(Spool, first).remaining_g = 600.0
    t = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    t.process(rep("RUNNING", 1, tray=0, layer=1, ams_mapping=[0]))
    t.bind_ams()
    t.process(rep("RUNNING", 40, tray=1, layer=55))
    t.process(rep("FINISH", 100))
    job = _job(ctx)
    assert _rows(job) == [(first, 100.0, 100.0, 75.0, ""), (backup, 150.0, 150.0, 150.0, "A1")]
    assert job.filaments[1].refill_pct == 40.0 or job.filaments[0].refill_pct == 40.0
    a = _spool(ctx, first)
    assert (a.remaining_g, a.status) == (0.0, "empty")


def test_multicolor_tray_change_is_not_a_refill(ctx, make_spool):
    black = make_spool("PLA", BLACK, remaining=1000.0)
    white = make_spool("PLA", "#FFFFFF", remaining=1000.0)
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PLA", BLACK), (0, 1, "PLA", "#FFFFFF")], tolerance=20)
    t = PrintTracker(ctx.session_factory, ctx.config)
    t.process(rep("RUNNING", 1, tray=0, layer=1, ams_mapping=[0, 1]))
    events = t.process(rep("RUNNING", 10, tray=1, layer=5))
    assert "job_refill" not in events
    assert _job(ctx).refills == []
    assert black and white


def test_refill_split_is_refunded_on_delete(client, ctx, refill_setup):
    first, backup, attach = refill_setup
    t = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    t.process(rep("RUNNING", 1, tray=0, layer=1, ams_mapping=[0]))
    t.bind_ams()
    t.process(rep("RUNNING", 40, tray=1, layer=55))
    t.process(rep("FINISH", 100))
    job = _job(ctx)
    with ctx.session() as s:
        job_service.delete_job(s, s.get(PrintJob, job.id), refund=True)
    a, b = _spool(ctx, first), _spool(ctx, backup)
    assert (a.remaining_g, a.status) == (100.0, "active")
    assert b.remaining_g == 1000.0


def test_resettling_a_refill_job_is_idempotent(ctx, refill_setup):
    """Elle 'tamamlandı' yapma / yeniden düşüm satırları ikiye katlamaz."""
    first, backup, attach = refill_setup
    t = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    t.process(rep("RUNNING", 1, tray=0, layer=1, ams_mapping=[0]))
    t.bind_ams()
    t.process(rep("RUNNING", 40, tray=1, layer=55))
    t.process(rep("FINISH", 100))
    with ctx.session() as s:
        job = s.query(PrintJob).one()
        job_service.mark_completed(s, job, settings_service.effective(s, ctx.config))
    job = _job(ctx)
    assert _rows(job) == [(first, 100.0, 100.0, 75.0, ""), (backup, 150.0, 150.0, 150.0, "A1")]
    assert _spool(ctx, backup).remaining_g == 850.0
    assert _spool(ctx, first).remaining_g == 0.0


def test_refill_appears_in_api(client, ctx, refill_setup):
    first, backup, attach = refill_setup
    t = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    t.process(rep("RUNNING", 1, tray=0, layer=1, ams_mapping=[0]))
    t.bind_ams()
    t.process(rep("RUNNING", 40, tray=1, layer=55))
    t.process(rep("FINISH", 100))
    jobs = client.get("/api/jobs").json()
    j = jobs[0]
    assert j["auto_refill"] is True and j["refills"][0]["to"] == "A2"
    refill_row = next(f for f in j["filaments"] if f["refill_from"])
    assert (refill_row["refill_from"], refill_row["ams_slot"], refill_row["match_source"]) == ("A1", "A2", "refill")


def test_legacy_db_gets_refill_columns(tmp_path):
    import sqlite3

    from app.config import AppConfig
    from app.context import AppContext

    db = tmp_path / "bambu_tracker.db"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE print_jobs (id INTEGER PRIMARY KEY, name VARCHAR(200));
        INSERT INTO print_jobs (id, name) VALUES (1, 'Eski');
        CREATE TABLE job_filaments (id INTEGER PRIMARY KEY, job_id INTEGER, filament_index INTEGER);
        INSERT INTO job_filaments (id, job_id, filament_index) VALUES (1, 1, 1);
    """)
    con.commit()
    con.close()
    c = AppContext(AppConfig(data_dir=tmp_path, start_services=False, seed_sample_data=False, env_path=tmp_path / ".env"))
    try:
        con = sqlite3.connect(db)
        jcols = {r[1] for r in con.execute("PRAGMA table_info(print_jobs)")}
        fcols = {r[1] for r in con.execute("PRAGMA table_info(job_filaments)")}
        assert "refills_json" in jcols and {"refill_from", "refill_pct"} <= fcols
        assert con.execute("SELECT name FROM print_jobs").fetchall() == [("Eski",)]
        con.close()
    finally:
        c.engine.dispose()


# ====================================================================== projeye baskı ekle


def _add_job(client, name, grams, cost, minutes):
    r = client.post("/api/jobs", json={"name": name, "status": "finished", "duration_min": minutes,
                                       "filaments": [{"material": "PLA", "color_hex": BLACK, "used_g": grams}]})
    assert r.status_code == 201, r.text
    job_id = r.json()["id"]
    with client.app.state.ctx.session() as s:
        job = s.get(PrintJob, job_id)
        job.filaments[0].cost = cost
        job.electricity_cost = 0.0
    return job_id


def test_add_prints_from_project_card_updates_totals(client):
    a = _add_job(client, "Gövde", 120.0, 60.0, 90)
    b = _add_job(client, "Kapak", 30.0, 15.0, 30)
    other = client.post("/api/projects", json={"name": "Diğer", "job_ids": [b]}).json()
    p = client.post("/api/projects", json={"name": "Lamba", "markup_percent": 50}).json()
    assert p["costs"]["job_count"] == 0

    r = client.post(f"/api/projects/{p['id']}/jobs", json={"job_ids": [a, b]})
    assert r.status_code == 200
    body = r.json()
    assert sorted(body["added"]) == [a, b]
    costs = body["project"]["costs"]
    assert costs["job_count"] == 2 and costs["total_grams"] == 150.0
    assert costs["total_seconds"] == 120 * 60 and costs["filament_cost"] == 75.0
    assert costs["suggested_price"] == 112.5
    assert sorted(j["id"] for j in body["project"]["jobs"]) == sorted([a, b])
    # baskı iki projede birden olabilir; liste "başka projede" etiketini gösterebilsin
    jobs = {j["id"]: j for j in client.get("/api/jobs?limit=5000").json()}
    assert sorted(jobs[b]["project_ids"]) == sorted([other["id"], p["id"]])
    # tekrar eklemek çoğaltmaz
    again = client.post(f"/api/projects/{p['id']}/jobs", json={"job_ids": [a]}).json()
    assert again["added"] == [] and again["project"]["costs"]["job_count"] == 2
    assert client.post(f"/api/projects/{p['id']}/jobs", json={"job_ids": [99999]}).status_code == 404


# ====================================================================== elektrik referansı


@pytest.mark.parametrize("key, watts", [("A1MINI", 95), ("A1", 130), ("P1P", 115), ("P1S", 115), ("X1C", 115),
                                         ("H2D", 185), ("H2C", 185), ("X2D", 185)])
def test_model_average_watts(key, watts):
    assert get_model(key).avg_watts == watts
    assert get_model(key).as_dict()["avg_watts"] == watts


def test_every_model_has_average_watts():
    assert all(60 <= m.avg_watts <= 400 for m in MODELS.values())
    assert energy.avg_watts(None) == DEFAULT_AVG_WATTS


def test_hourly_cost_reference_calculation():
    # 185 W × 4,60 ₺/kWh = 0,851 ₺/saat  (~₺0,85 / saat)
    assert energy.hourly_cost(185, 4.6) == pytest.approx(0.851)
    assert energy.hourly_cost(95, 0.18) == pytest.approx(0.0171)
    assert energy.hourly_cost(-5, 3) == 0.0
    s = energy.suggestion(get_model("X2D"), "TRY")
    assert (s["avg_watts"], s["price_per_kwh"], round(s["hourly_cost"], 2)) == (185, 4.6, 0.85)
    assert energy.suggestion(get_model("A1MINI"), "XXX")["price_per_kwh"] is None
    assert {"TRY", "USD", "EUR", "GBP"} <= set(energy.REFERENCE_TARIFFS)


def test_user_can_override_reference_tariff(client):
    r = client.put("/api/settings", json={"reference_tariffs": {"TRY": 5.25}, "currency": "TRY"})
    assert r.status_code == 200, r.text
    view = client.get("/api/settings").json()
    assert view["reference_tariffs"]["TRY"] == 5.25 and view["reference_tariffs_custom"] == {"TRY": 5.25}
    assert view["reference_tariffs"]["USD"] == energy.REFERENCE_TARIFFS["USD"]
    sug = client.get("/api/settings/energy-suggestion?currency=TRY").json()
    assert sug["price_per_kwh"] == 5.25
    # null -> varsayılana döner
    client.put("/api/settings", json={"reference_tariffs": {"TRY": None}})
    assert client.get("/api/settings").json()["reference_tariffs"]["TRY"] == energy.REFERENCE_TARIFFS["TRY"]


def test_settings_expose_hourly_cost_and_model_watts(client):
    client.put("/api/settings", json={"printer_model": "X2D", "printer_power_w": 185, "electricity_price": 4.6})
    view = client.get("/api/settings").json()
    assert view["model_avg_watts"] == 185
    assert view["electricity_hourly_cost"] == pytest.approx(0.851)
    sug = client.get("/api/settings/energy-suggestion?currency=USD").json()
    assert sug["model_key"] == "X2D" and sug["avg_watts"] == 185 and sug["price_per_kwh"] == 0.18


def test_ui_has_new_controls():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "app/static/index.html").read_text(encoding="utf-8")
    js = (root / "app/static/app.js").read_text(encoding="utf-8")
    for text in ("Yazıcı Modelime Göre Öner", "Baskı Ekle", "Yeni Makara Ekle", "Auto-Refill", "markupChips"):
        assert text in html
    assert "markupChips: [0, 30, 50, 100]" in js
    assert "Yeni Makara (Eşleşmedi)" in js and "globalRateLabel" in js
