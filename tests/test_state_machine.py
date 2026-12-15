"""Baskı durum makinesi testleri."""
from __future__ import annotations

import pytest

from app.models import PrintJob, Spool
from app.services import ams as ams_service
from app.services import jobs as job_service
from app.services import settings_service
from app.services.print_tracker import PrintTracker
from app.services.threemf_builder import FilamentSpec, build_3mf
from app.services.threemf_parser import parse_3mf


def rep(state, pct=None, name="Dişli Seti"):
    d = {"gcode_state": state, "subtask_name": name, "gcode_file": f"{name}.gcode.3mf"}
    if pct is not None:
        d["mc_percent"] = pct
    return d


@pytest.fixture
def setup(ctx, make_spool):
    """Siyah PLA makarası AMS A1'e bağlı; her baskı 50 g siyah PLA kullanır."""
    spool_id = make_spool("PLA", "#161616", remaining=1000.0, price=750.0)
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, 0, "PLA", "#000000")], tolerance=20)
    blob = build_3mf("Dişli Seti", [FilamentSpec(type="PLA", color="#000000", used_g=50.0, used_m=16.8)], prediction_s=3600)

    def attach(job_id, data):
        with ctx.session() as s:
            job = s.get(PrintJob, job_id)
            job_service.attach_project(
                s, job, parse_3mf(blob), ctx.config.thumbnails_dir, settings_service.effective(s, ctx.config)
            )

    tracker = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    return tracker, spool_id


def _spool(ctx, spool_id) -> Spool:
    with ctx.session() as s:
        return s.get(Spool, spool_id)


def _jobs(ctx):
    with ctx.session() as s:
        return s.query(PrintJob).order_by(PrintJob.id).all()


def test_stale_finish_is_ignored(ctx, setup):
    tracker, spool_id = setup
    events = tracker.process(rep("FINISH", 100, name="Eski Baskı"))
    assert "stale_finish_ignored" in events
    assert _jobs(ctx) == []
    assert _spool(ctx, spool_id).remaining_g == 1000.0
    # PREPARE -> FINISH (RUNNING hiç görülmedi) de yok sayılır
    tracker.process(rep("PREPARE", 0))
    tracker.process(rep("FINISH", 100))
    assert _jobs(ctx) == []
    tracker.process(rep("FAILED", 0))
    assert _jobs(ctx) == []


def test_running_then_finish_deducts_full_amount(ctx, setup):
    tracker, spool_id = setup
    tracker.process(rep("FINISH", 100, name="Önceki"))  # sahte ilk sinyal
    tracker.process(rep("PREPARE", 0))
    events = tracker.process(rep("RUNNING", 1))
    assert "job_started" in events
    jobs = _jobs(ctx)
    assert len(jobs) == 1 and jobs[0].status == "running"
    assert _spool(ctx, spool_id).remaining_g == 1000.0  # baskı sürerken düşüm yok
    for p in (25, 50, 99):
        tracker.process(rep("RUNNING", p))
    events = tracker.process(rep("FINISH", 100))
    assert "job_finished" in events
    job = _jobs(ctx)[0]
    assert job.status == "finished"
    assert job.progress == 100.0
    assert job.needs_assignment is False
    assert job.filaments[0].used_g == pytest.approx(50.0)
    assert job.filaments[0].deducted_g == pytest.approx(50.0)
    assert job.filaments[0].cost == pytest.approx(37.5)
    assert _spool(ctx, spool_id).remaining_g == pytest.approx(950.0)
    # Tekrarlanan FINISH raporları ikinci kez düşmez
    tracker.process(rep("FINISH", 100))
    tracker.process(rep("FINISH", 100))
    assert _spool(ctx, spool_id).remaining_g == pytest.approx(950.0)
    assert len(_jobs(ctx)) == 1


def test_running_then_failed_deducts_proportionally(ctx, setup):
    tracker, spool_id = setup
    for p in (0, 10, 25, 40):
        tracker.process(rep("RUNNING", p))
    # Yazıcı FAILED raporunda yüzdeyi sıfırlayabilir: son RUNNING yüzdesi (%40) kullanılmalı
    events = tracker.process(rep("FAILED", 0))
    assert "job_failed" in events
    job = _jobs(ctx)[0]
    assert job.status == "failed"
    assert job.progress == pytest.approx(40.0)
    assert job.filaments[0].used_g == pytest.approx(20.0)
    assert _spool(ctx, spool_id).remaining_g == pytest.approx(980.0)


def test_failed_report_percent_is_used_when_higher(ctx, setup):
    tracker, spool_id = setup
    tracker.process(rep("RUNNING", 30))
    tracker.process(rep("FAILED", 40))
    assert _jobs(ctx)[0].progress == pytest.approx(40.0)
    assert _spool(ctx, spool_id).remaining_g == pytest.approx(980.0)


def test_pause_keeps_job_armed(ctx, setup):
    tracker, spool_id = setup
    tracker.process(rep("RUNNING", 20))
    tracker.process(rep("PAUSE", 20))
    tracker.process(rep("RUNNING", 60))
    tracker.process(rep("FINISH", 100))
    assert _jobs(ctx)[0].status == "finished"
    assert _spool(ctx, spool_id).remaining_g == pytest.approx(950.0)


def test_restart_recovers_running_job(ctx, setup):
    tracker, spool_id = setup
    tracker.process(rep("RUNNING", 70))
    # uygulama yeniden başladı: yeni tracker DB'deki running işi sahiplenir
    tracker2 = PrintTracker(ctx.session_factory, ctx.config)
    assert tracker2.armed and tracker2.active_job_id == _jobs(ctx)[0].id
    tracker2.process(rep("RUNNING", 80))
    tracker2.process(rep("FINISH", 100))
    assert len(_jobs(ctx)) == 1
    assert _jobs(ctx)[0].status == "finished"
    assert _spool(ctx, spool_id).remaining_g == pytest.approx(950.0)


def test_new_task_while_armed_closes_previous(ctx, setup):
    tracker, spool_id = setup
    tracker.process(rep("RUNNING", 50, name="Birinci"))
    tracker.process(rep("RUNNING", 5, name="İkinci"))
    jobs = _jobs(ctx)
    assert len(jobs) == 2
    assert jobs[0].status == "failed" and jobs[0].progress == pytest.approx(50.0)
    assert jobs[1].status == "running"


def test_job_without_3mf_data_becomes_unassigned(ctx, make_spool):
    tracker = PrintTracker(ctx.session_factory, ctx.config)  # 3MF hiç gelmiyor
    tracker.process(rep("RUNNING", 10))
    tracker.process(rep("FINISH", 100))
    job = _jobs(ctx)[0]
    assert job.status == "finished"
    assert job.filaments == []
    assert job.needs_assignment is True
