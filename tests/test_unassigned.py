"""Atanmamış baskı kuyruğu ve sonradan makara atama testleri."""
from __future__ import annotations

import pytest

from app.models import PrintJob, Spool
from app.services import ams as ams_service
from app.services import jobs as job_service
from app.services import settings_service
from app.services.print_tracker import PrintTracker
from app.services.threemf_builder import FilamentSpec, build_3mf
from app.services.threemf_parser import parse_3mf


def _run_print(ctx, blob, fail_at=None):
    def attach(job_id, data):
        with ctx.session() as s:
            job_service.attach_project(
                s, s.get(PrintJob, job_id), parse_3mf(blob), ctx.config.thumbnails_dir,
                settings_service.effective(s, ctx.config),
            )

    t = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    t.process({"gcode_state": "RUNNING", "mc_percent": 0, "subtask_name": "Kanca"})
    if fail_at:
        t.process({"gcode_state": "RUNNING", "mc_percent": fail_at, "subtask_name": "Kanca"})
        t.process({"gcode_state": "FAILED", "mc_percent": fail_at, "subtask_name": "Kanca"})
    else:
        t.process({"gcode_state": "FINISH", "mc_percent": 100, "subtask_name": "Kanca"})
    with ctx.session() as s:
        return s.query(PrintJob).order_by(PrintJob.id.desc()).first().id


def test_no_match_goes_to_unassigned_then_assigned(ctx, make_spool):
    green_id = make_spool("PLA", "#00AE42", remaining=500.0, price=800.0)
    make_spool("PLA", "#161616")
    with ctx.session() as s:  # AMS'te yeşil değil kırmızı görünüyor -> eşleşme yok
        ams_service.sync_trays(s, [(0, 0, "PLA", "#C12E1F")], tolerance=20)
    blob = build_3mf("Kanca", [FilamentSpec(type="PLA", color="#C12E1F", used_g=30.0)])
    job_id = _run_print(ctx, blob)

    with ctx.session() as s:
        job = s.get(PrintJob, job_id)
        assert job.status == "finished"
        assert job.needs_assignment is True
        assert job.filaments[0].spool_id is None
        assert job.filaments[0].used_g == pytest.approx(30.0)  # veri kaybolmadı
        assert [j.id for j in job_service.unassigned_jobs(s)] == [job_id]
        assert s.get(Spool, green_id).remaining_g == 500.0

        job_service.assign_job(s, job, [{"id": job.filaments[0].id, "spool_id": green_id, "used_g": 30.0}])
        assert job.needs_assignment is False
        assert job.filaments[0].deducted_g == pytest.approx(30.0)
        assert job.filaments[0].cost == pytest.approx(24.0)
        assert s.get(Spool, green_id).remaining_g == pytest.approx(470.0)
        assert job_service.unassigned_jobs(s) == []


def test_choose_required_slot_leads_to_unassigned_and_api_assignment(client):
    ctx = client.app.state.ctx
    a = client.post("/api/spools", json={"material": "PLA", "color_hex": "#161616", "color_name": "Siyah A", "price_per_kg": 1000}).json()
    b = client.post("/api/spools", json={"material": "PLA", "color_hex": "#121212", "color_name": "Siyah B", "price_per_kg": 500}).json()
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PLA", "#000000")], tolerance=20)
    ams = client.get("/api/ams").json()
    assert ams["units"][0]["slots"][0]["match_status"] == "choose"

    blob = build_3mf("Kanca", [FilamentSpec(type="PLA", color="#000000", used_g=100.0)])
    job_id = _run_print(ctx, blob, fail_at=40)

    unassigned = client.get("/api/jobs/unassigned").json()
    assert [j["id"] for j in unassigned] == [job_id]
    job = unassigned[0]
    assert job["status"] == "failed"
    assert job["filaments"][0]["used_g"] == pytest.approx(40.0)  # %40 orantı

    fid = job["filaments"][0]["id"]
    r = client.post(f"/api/jobs/{job_id}/assign", json={"items": [{"id": fid, "spool_id": b["id"]}]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["needs_assignment"] is False
    assert body["filaments"][0]["spool_id"] == b["id"]
    assert client.get(f"/api/spools/{b['id']}").json()["remaining_g"] == pytest.approx(960.0)

    # Yanlış makara seçildi -> başka makaraya taşı + gramajı elle düzelt (iade + yeniden düşüm)
    r = client.post(f"/api/jobs/{job_id}/assign", json={"items": [{"id": fid, "spool_id": a["id"], "used_g": 45.5}]})
    assert r.status_code == 200
    assert client.get(f"/api/spools/{b['id']}").json()["remaining_g"] == pytest.approx(1000.0)
    assert client.get(f"/api/spools/{a['id']}").json()["remaining_g"] == pytest.approx(954.5)
    assert r.json()["filaments"][0]["cost"] == pytest.approx(45.5)

    # Silerken gramaj iadesi
    assert client.delete(f"/api/jobs/{job_id}?refund=true").status_code == 204
    assert client.get(f"/api/spools/{a['id']}").json()["remaining_g"] == pytest.approx(1000.0)
    assert client.get("/api/jobs/unassigned").json() == []


def test_job_without_filament_data_can_be_filled_manually(client):
    ctx = client.app.state.ctx
    sp = client.post("/api/spools", json={"material": "PETG", "color_hex": "#000000", "remaining_g": 300}).json()
    t = PrintTracker(ctx.session_factory, ctx.config)
    t.process({"gcode_state": "RUNNING", "mc_percent": 5, "subtask_name": "Veri Yok"})
    t.process({"gcode_state": "FINISH", "mc_percent": 100, "subtask_name": "Veri Yok"})
    job = client.get("/api/jobs/unassigned").json()[0]
    assert job["filaments"] == []
    r = client.post(f"/api/jobs/{job['id']}/assign", json={"items": [{"spool_id": sp["id"], "used_g": 12.5}]})
    assert r.status_code == 200
    assert r.json()["needs_assignment"] is False
    assert r.json()["filaments"][0]["material"] == "PETG"
    assert client.get(f"/api/spools/{sp['id']}").json()["remaining_g"] == pytest.approx(287.5)


def test_slot_selection_during_print_is_used_at_finish(ctx, make_spool):
    a = make_spool("PLA", "#161616")
    make_spool("PLA", "#121212")
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PLA", "#000000")], tolerance=20)
    blob = build_3mf("Kanca", [FilamentSpec(type="PLA", color="#000000", used_g=10.0)])

    def attach(job_id, data):
        with ctx.session() as s:
            job_service.attach_project(s, s.get(PrintJob, job_id), parse_3mf(blob), ctx.config.thumbnails_dir,
                                       settings_service.effective(s, ctx.config))

    t = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    t.process({"gcode_state": "RUNNING", "mc_percent": 0, "subtask_name": "Kanca"})
    with ctx.session() as s:  # kullanıcı baskı sırasında "Seçim Gerekli" slotunda seçim yapar
        from app.models import AmsSlot

        ams_service.assign_slot(s, s.query(AmsSlot).first(), a)
    t.process({"gcode_state": "FINISH", "mc_percent": 100, "subtask_name": "Kanca"})
    with ctx.session() as s:
        job = s.query(PrintJob).first()
        assert job.needs_assignment is False
        assert job.filaments[0].spool_id == a
        assert s.get(Spool, a).remaining_g == pytest.approx(990.0)
