"""AMS slotundan makara bağlama, %95 / FINISH kuralları, elle tamamlama ve teşhis endpoint'i."""
from __future__ import annotations

import pytest

from app.models import PrintJob, Spool
from app.services import ams as ams_service
from app.services import jobs as job_service
from app.services import settings_service
from app.services.print_tracker import PrintTracker
from app.services.threemf_builder import FilamentSpec, build_3mf
from app.services.threemf_parser import parse_3mf

TRAYS = [
    (0, 0, "PLA", "#161616"),
    (0, 1, "PETG", "#161616"),
    (0, 2, "PLA", "#F98C36"),
    (0, 3, "PLA", "#FFFFFF"),
]
AMS_UNITS = {"ams": [{"id": "0", "tray": [{"id": str(i)} for i in range(4)]}]}


def rep(state, pct=None, name="SOGUTMA FANI_plate_3", tray=None, layer=None, **extra):
    d = {"gcode_state": state, "subtask_name": name, "gcode_file": "/data/Metadata/plate_3.gcode"}
    if pct is not None:
        d["mc_percent"] = pct
    if tray is not None:
        d["ams"] = {**AMS_UNITS, "tray_now": str(tray)}
    if layer is not None:
        d["layer_num"] = layer
    d.update(extra)
    return d


@pytest.fixture
def inventory(ctx, make_spool):
    ids = {
        "pla_black": make_spool("PLA", "#161616", remaining=1000.0, color_name="Siyah"),
        "petg_black": make_spool("PETG", "#161616", remaining=1000.0, color_name="Siyah"),
        "pla_orange": make_spool("PLA", "#F98C36", remaining=1000.0, color_name="Turuncu"),
        "pla_white": make_spool("PLA", "#FFFFFF", remaining=1000.0, color_name="Beyaz"),
    }
    with ctx.session() as s:
        ams_service.sync_trays(s, TRAYS, tolerance=20)
    return ids


def _job(ctx, job_id=None) -> PrintJob:
    with ctx.session() as s:
        q = s.query(PrintJob)
        job = s.get(PrintJob, job_id) if job_id else q.order_by(PrintJob.id.desc()).first()
        s.expunge_all()
        return job


def _remaining(ctx, spool_id) -> float:
    with ctx.session() as s:
        return s.get(Spool, spool_id).remaining_g


# ------------------------------------------------------------------ AMS bağlama


def test_active_tray_binds_spool_without_3mf_and_only_grams_are_missing(ctx, inventory):
    """Gerçek yazıcı senaryosu: 3MF yok, A2 (PETG siyah) aktif."""
    t = PrintTracker(ctx.session_factory, ctx.config)
    t.process(rep("RUNNING", 0, tray=1, layer=0))  # ısınma: henüz bağlanmaz
    job = _job(ctx)
    assert job.filaments == []
    events = t.process(rep("RUNNING", 5, tray=1, layer=3))
    assert "job_ams_bound" in events
    job = _job(ctx)
    assert [(f.ams_slot, f.material, f.spool_id) for f in job.filaments] == [("A2", "PETG", inventory["petg_black"])]
    assert job.filaments[0].spool_label.startswith("Siyah PETG")

    t.process(rep("FINISH", 98))
    job = _job(ctx)
    assert job.status == "finished" and job.progress == 100.0
    assert job.filaments[0].spool_id == inventory["petg_black"]  # bitişte de atanmış
    assert job.needs_assignment is True  # gramaj bilinmiyor -> yalnızca gramaj istenir
    assert _remaining(ctx, inventory["petg_black"]) == 1000.0


def test_ams_mapping_binds_3mf_filaments_to_mapped_slots(ctx, inventory):
    blob = build_3mf("Çift Renk", [
        FilamentSpec(type="PLA", color="#000000", used_g=20.0),
        FilamentSpec(type="PLA", color="#FFFFFF", used_g=5.0),
    ])

    def attach(job_id, data):
        with ctx.session() as s:
            job_service.attach_project(s, s.get(PrintJob, job_id), parse_3mf(blob), ctx.config.thumbnails_dir,
                                       settings_service.effective(s, ctx.config))

    t = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    # filament 1 -> A3 (turuncu!), filament 2 -> A4: renk değil, yazıcının eşlemesi esas alınır
    t.process(rep("RUNNING", 1, tray=2, layer=1, ams_mapping=[2, 3]))
    t.bind_ams()  # 3MF ekli olduktan sonra (printer_manager bunu fetch sonrası yapar)
    job = _job(ctx)
    assert [(f.ams_slot, f.spool_id) for f in job.filaments] == [
        ("A3", inventory["pla_orange"]), ("A4", inventory["pla_white"])
    ]
    t.process(rep("FINISH", 100))
    assert _remaining(ctx, inventory["pla_orange"]) == 980.0
    assert _remaining(ctx, inventory["pla_white"]) == 995.0
    assert _job(ctx).needs_assignment is False


def test_single_filament_binds_to_the_only_used_tray(ctx, inventory):
    blob = build_3mf("Fan", [FilamentSpec(type="PETG", color="#000000", used_g=23.4)])

    def attach(job_id, data):
        with ctx.session() as s:
            job_service.attach_project(s, s.get(PrintJob, job_id), parse_3mf(blob), ctx.config.thumbnails_dir,
                                       settings_service.effective(s, ctx.config))

    t = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    t.process(rep("RUNNING", 2, tray=1, layer=2))
    t.process(rep("FINISH", 99))
    job = _job(ctx)
    assert job.filaments[0].spool_id == inventory["petg_black"] and job.filaments[0].ams_slot == "A2"
    assert _remaining(ctx, inventory["petg_black"]) == pytest.approx(976.6)
    assert job.needs_assignment is False


def test_empty_or_unmatched_slot_stays_unassigned(ctx, make_spool):
    make_spool("PLA", "#161616")
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PETG", "#00FF00")], tolerance=20)  # envanterde karşılığı yok
    t = PrintTracker(ctx.session_factory, ctx.config)
    t.process(rep("RUNNING", 5, tray=0, layer=2))
    t.process(rep("FINISH", 100))
    job = _job(ctx)
    assert [(f.ams_slot, f.spool_id) for f in job.filaments] == [("A1", None)]
    assert job.needs_assignment is True


@pytest.mark.parametrize("value,has_ams,expected", [
    (1, True, (0, 1)), ("5", True, (1, 1)), (254, True, (255, 0)), (255, True, None),
    (255, False, (255, 0)), (-1, True, None), ({"ams_id": 0, "slot_id": 2}, True, (0, 2)), ("x", True, None),
])
def test_tray_key(value, has_ams, expected):
    assert job_service.tray_key(value, has_ams) == expected


# ------------------------------------------------------------------ %98 / %95 kuralları


def test_finish_at_98_percent_closes_as_100_with_full_grams(ctx, inventory):
    blob = build_3mf("Fan", [FilamentSpec(type="PETG", color="#161616", used_g=23.4)])

    def attach(job_id, data):
        with ctx.session() as s:
            job_service.attach_project(s, s.get(PrintJob, job_id), parse_3mf(blob), ctx.config.thumbnails_dir,
                                       settings_service.effective(s, ctx.config))

    t = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    t.process(rep("RUNNING", 50, tray=1, layer=10))
    t.process(rep("RUNNING", 98))
    t.process(rep("FINISH", 98))
    job = _job(ctx)
    assert (job.status, job.progress) == ("finished", 100.0)
    assert job.filaments[0].used_g == pytest.approx(23.4)


@pytest.mark.parametrize("next_report", [rep("IDLE", 0), rep("RUNNING", 1, name="Başka Baskı")])
def test_missed_end_at_95_plus_is_completed_on_restart(ctx, inventory, next_report):
    """Uygulama yeniden açıldı: DB'de %98'de 'yazdırılıyor' kayıt; yazıcı IDLE ya da başka baskıda."""
    t1 = PrintTracker(ctx.session_factory, ctx.config)
    t1.process(rep("RUNNING", 50, tray=1, layer=10))
    t1.process(rep("RUNNING", 98))
    old_id = t1.active_job_id

    t2 = PrintTracker(ctx.session_factory, ctx.config)  # yeniden başlatma -> _restore
    assert t2.active_job_id == old_id and t2.last_percent == 98.0
    t2.process(next_report)
    assert _job(ctx, old_id).status == "finished" and _job(ctx, old_id).progress == 100.0


def test_missed_end_below_95_stays_failed(ctx, inventory):
    t = PrintTracker(ctx.session_factory, ctx.config)
    t.process(rep("RUNNING", 60, tray=1, layer=10))
    t.process(rep("IDLE", 0))
    job = _job(ctx)
    assert job.status == "failed" and job.progress == 60.0


def test_explicit_failed_state_is_not_converted(ctx, inventory):
    t = PrintTracker(ctx.session_factory, ctx.config)
    t.process(rep("RUNNING", 97, tray=1, layer=10))
    t.process(rep("FAILED", 97))
    assert _job(ctx).status == "failed"


# ------------------------------------------------------------------ API: elle tamamlama + teşhis


def test_mark_completed_endpoint_for_failed_and_stuck_jobs(client):
    sp = client.post("/api/spools", json={"material": "PETG", "color_hex": "#161616", "price_per_kg": 1000}).json()
    job = client.post("/api/jobs", json={
        "name": "Takılı", "status": "failed", "progress": 98, "duration_min": 60,
        "filaments": [{"spool_id": sp["id"], "used_g": 10}],
    }).json()
    r = client.post(f"/api/jobs/{job['id']}/complete")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "finished" and r.json()["progress"] == 100.0
    assert client.post("/api/jobs/999999/complete").status_code == 404

    ctx = client.app.state.ctx
    with ctx.session() as s:  # uygulama kapalıyken kalmış 'running' kayıt (tracker'ın aktif işi değil)
        stuck = job_service.create_running_job(s, name="Eski", started_at=None)
        stuck_id = stuck.id
    ctx.manager.tracker.reset()
    r = client.post(f"/api/jobs/{stuck_id}/complete")
    assert r.status_code == 200 and r.json()["status"] == "finished"


def test_mark_completed_refuses_job_that_is_still_printing(client):
    ctx = client.app.state.ctx
    mgr = ctx.manager
    mgr.state = {"gcode_state": "RUNNING"}
    mgr.tracker.process(rep("RUNNING", 10))
    r = client.post(f"/api/jobs/{mgr.tracker.active_job_id}/complete")
    assert r.status_code == 409


def test_debug_printer_endpoint(client):
    mgr = client.app.state.ctx.manager
    mgr.ingest({"print": {"command": "project_file", "subtask_name": "SOGUTMA FANI_plate_3",
                          "param": "Metadata/plate_3.gcode", "ams_mapping": [1]}})
    mgr.ingest({"print": {"command": "push_status", **rep("RUNNING", 12, tray=1, layer=4)}})
    d = client.get("/api/debug/printer").json()
    m = d["mqtt"]
    assert m["subtask_name"] == "SOGUTMA FANI_plate_3"
    assert m["gcode_file"] == "/data/Metadata/plate_3.gcode"
    assert m["gcode_state"] == "RUNNING" and m["mc_percent"] == 12
    assert m["tray_now"] == "1" and m["ams_mapping"] == [1] and m["plate_index"] == 3
    assert d["tracker"]["trays_used"] == [[0, 1]] and d["tracker"]["ams_mapping"] == [[0, 1]]
    assert "files" in d["ftps"]
