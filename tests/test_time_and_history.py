"""UTC saklama/gösterim, süre hesabı, baskı kimliği ve otomatik senkronizasyon."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app.context import AppContext
from app.models import PrintJob, Spool
from app.services import jobs as job_service
from app.services import print_history, printer_manager, settings_service, studio_cache
from app.services.ftps_client import RemoteFile
from app.services.print_tracker import MISSED_END_NOTE, PrintTracker
from app.services.threemf_builder import FilamentSpec, build_3mf
from app.timeutil import iso_utc, to_local, utcnow

UTC = timezone.utc
T0 = datetime(2026, 12, 14, 8, 10, 0, tzinfo=UTC)
NAME = "SOGUTMA FANI_plate_3"


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now

    def add(self, **kw):
        self.now += timedelta(**kw)


def rep(state, pct=None, remaining=None, pid=None, name=NAME):
    d = {"gcode_state": state, "subtask_name": name, "gcode_file": "/data/Metadata/plate_3.gcode"}
    for key, value in (("mc_percent", pct), ("mc_remaining_time", remaining), ("subtask_id", pid)):
        if value is not None:
            d[key] = value
    return d


def jobs(ctx):
    with ctx.session() as s:
        return s.query(PrintJob).order_by(PrintJob.id).all()


# ------------------------------------------------------------------ saat dilimi


def test_dates_are_stored_and_returned_as_utc_iso(client, config):
    body = {"name": "Elle", "duration_min": 90, "finished_at": "2026-12-14T13:00:00+03:00"}
    job = client.post("/api/jobs", json=body).json()
    assert (job["started_at"], job["finished_at"]) == ("2026-12-14T08:30:00Z", "2026-12-14T10:00:00Z")
    assert job["duration_s"] == 5400
    raw = sqlite3.connect(config.db_path).execute("SELECT finished_at FROM print_jobs").fetchone()[0]
    assert raw == "2026-12-14T10:00:00Z"
    assert client.get("/api/backup/json").json()["print_jobs"][0]["finished_at"] == raw


def test_old_database_is_migrated_without_shifting_times(config):
    AppContext(config).engine.dispose()
    db = sqlite3.connect(config.db_path)
    for col in ("printer_job_id", "file_mtime", "expected_end_at"):
        db.execute(f"ALTER TABLE print_jobs DROP COLUMN {col}") if sqlite3.sqlite_version_info >= (3, 35) else None
    db.execute(
        "INSERT INTO print_jobs (name,file_name,printer_task,plate_index,source,status,needs_assignment,started_at,"
        "estimated_s,duration_s,progress,thumbnail,electricity_cost,notes,is_sample,created_at"
        + (",printer_job_id" if sqlite3.sqlite_version_info < (3, 35) else "") +
        ") VALUES ('Eski','','',1,'printer','finished',0,'2026-12-14 08:10:17.000000',0,0,100,'',0,'',0,"
        "'2026-12-14 08:10:17.000000'" + (",''" if sqlite3.sqlite_version_info < (3, 35) else "") + ")"
    )
    db.commit()
    db.close()
    for _ in range(2):  # ikinci açılış hiçbir şeyi değiştirmez
        ctx = AppContext(config)
        job = jobs(ctx)[0]
        ctx.engine.dispose()
        assert job.started_at == datetime(2026, 12, 14, 8, 10, 17, tzinfo=UTC)
        assert to_local(job.started_at).strftime("%H:%M") == "11:10"
        assert job.printer_job_id == "" and job.finished_at is None
    raw = sqlite3.connect(config.db_path).execute("SELECT started_at, created_at FROM print_jobs").fetchone()
    assert raw == ("2026-12-14T08:10:17Z", "2026-12-14T08:10:17Z")


def test_monthly_stats_use_turkish_month_boundary(client):
    now = to_local(utcnow())
    month_start = now.replace(day=1, hour=0, minute=30, second=0)  # UTC'de hâlâ önceki ay
    client.post("/api/jobs", json={"name": "Gece", "finished_at": month_start.isoformat()})
    assert client.get("/api/stats/charts?months=2").json()["monthly_success"] == [0, 1]


# ------------------------------------------------------------------ süre ve baskı kimliği


def test_observed_print_uses_real_elapsed_time(ctx):
    clock = Clock()
    t = PrintTracker(ctx.session_factory, ctx.config, clock=clock)
    t.process(rep("RUNNING", 0, 60, "1"))
    for pct in range(4, 101, 4):
        clock.add(minutes=3)
        t.process(rep("RUNNING", pct, 1, "1"))
    t.process(rep("FINISH", 100, 0, "1"))
    job = jobs(ctx)[0]
    assert job.duration_s == 75 * 60 and job.notes == ""


def test_end_while_app_closed_uses_expected_end_not_now(ctx):
    """36 dk'lık baskı, uygulama ertesi sabah açıldığı için 14 saat görünüyordu."""
    clock = Clock()
    PrintTracker(ctx.session_factory, ctx.config, clock=clock).process(rep("RUNNING", 10, 36, "1"))
    clock.add(hours=14)
    PrintTracker(ctx.session_factory, ctx.config, clock=clock).process(rep("FINISH", 100, 0, "1"))
    job = jobs(ctx)[0]
    assert job.status == "finished"
    assert job.finished_at == T0 + timedelta(minutes=36)
    assert job.duration_s == 40 * 60  # %10'da yakalandı: 4 dk önce başlamıştı


@pytest.mark.parametrize("old_id,new_id", [("111", "222"), (None, "222"), (None, None)])
def test_reprint_of_same_file_becomes_separate_job(ctx, old_id, new_id):
    """Gerçek olay: 96 dk'lık baskı bitti, aynı adla 264 dk'lık yeni baskı başladı; tek kayıt görünüyordu."""
    clock = Clock()
    PrintTracker(ctx.session_factory, ctx.config, clock=clock).process(rep("RUNNING", 0, 96, old_id))
    clock.add(minutes=110)
    t = PrintTracker(ctx.session_factory, ctx.config, clock=clock)
    events = t.process(rep("RUNNING", 0, 264, new_id))
    assert events[:2] == ["job_finished", "job_started"]
    old, new = jobs(ctx)
    assert (old.status, old.duration_s, old.notes) == ("finished", 96 * 60, MISSED_END_NOTE)
    assert (new.status, new.started_at, new.printer_job_id) == ("running", clock.now, new_id or "")


def test_interrupted_by_new_print_before_expected_end_is_failed(ctx):
    clock = Clock()
    PrintTracker(ctx.session_factory, ctx.config, clock=clock).process(rep("RUNNING", 20, 200, "1"))
    clock.add(minutes=30)
    PrintTracker(ctx.session_factory, ctx.config, clock=clock).process(rep("RUNNING", 0, 50, "2"))
    old = jobs(ctx)[0]
    assert old.status == "failed" and old.progress == 20 and old.finished_at == clock.now


def test_same_print_survives_restart_pause_and_late_id(ctx):
    clock = Clock()
    t = PrintTracker(ctx.session_factory, ctx.config, clock=clock)
    t.process(rep("RUNNING", 0, 96, "eski"))
    clock.add(seconds=5)
    t.process(rep("RUNNING", 0, 96, "yeni"))  # ilk rapor önceki kimliği taşıyordu
    clock.add(hours=5)  # duraklatılmış, uygulama kapalı
    t = PrintTracker(ctx.session_factory, ctx.config, clock=clock)
    t.process(rep("PAUSE", 40, 60, "yeni"))
    t.process(rep("RUNNING", 41, 59, "yeni"))
    assert [(j.status, j.printer_job_id) for j in jobs(ctx)] == [("running", "yeni")]


# ------------------------------------------------------------------ FTPS: ad + mtime


class FakeFTPS:
    files: dict = {}

    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def list_3mf(self):
        found = [RemoteFile(p, 1, m) for p, (m, _) in self.files.items()]
        return sorted(found, key=lambda f: f.modified, reverse=True)

    def find_active_3mf(self, *names):
        return None

    def download(self, path):
        return self.files[path][1]


@pytest.fixture
def real(ctx, tmp_path, monkeypatch):
    """Gerçek mod + sahte FTPS; Studio klasörü boş."""
    monkeypatch.setattr(printer_manager, "BambuFTPS", FakeFTPS)
    monkeypatch.setattr(printer_manager, "FIRST_REPORT_WAIT_S", 0)
    monkeypatch.setattr(studio_cache, "studio_root", lambda: tmp_path / "studio")
    monkeypatch.setattr(FakeFTPS, "files", {})
    ctx.manager.mode = "real"
    return ctx.manager


def blob(name="Kutu", minutes=60):
    return build_3mf(name, [FilamentSpec(type="PLA", color="#161616", used_g=50.0)], prediction_s=minutes * 60)


def auto(mgr):
    with mgr._sync_lock:
        return mgr._sync_files(10, automatic=True)


def track_since(ctx, when):
    with ctx.session() as s:
        settings_service.set_value(s, print_history.AUTO_SINCE_KEY, iso_utc(when))


def test_auto_sync_dedupes_by_name_and_mtime(ctx, real):
    first = utcnow() - timedelta(hours=10)
    track_since(ctx, first - timedelta(days=1))
    FakeFTPS.files = {"/cache/Kutu.gcode.3mf": (first, blob())}
    assert len(auto(real)["imported"]) == 1
    assert auto(real)["imported"] == []
    job = jobs(ctx)[0]
    assert (job.started_at, job.finished_at, job.duration_s) == (first, first + timedelta(hours=1), 3600)
    # Aynı ad, yeni mtime -> yeni baskı
    FakeFTPS.files = {"/cache/Kutu.gcode.3mf": (first + timedelta(hours=5), blob())}
    assert len(auto(real)["imported"]) == 1
    assert len(jobs(ctx)) == 2


def test_auto_sync_ignores_old_current_and_unfinished_files(ctx, real, make_spool):
    spool = make_spool("PLA", "#161616")
    now = utcnow()
    track_since(ctx, now - timedelta(days=1))
    FakeFTPS.files = {
        "/Agustos.gcode.3mf": (now - timedelta(days=120), blob("Agustos")),   # takip öncesi
        "/Yeni.gcode.3mf": (now - timedelta(minutes=10), blob("Yeni")),       # 60 dk sürer, bitmiş olamaz
        "/Basilan.gcode.3mf": (now - timedelta(hours=5), blob("Basilan")),    # uzun süredir duraklatılmış
    }
    real.state = {"gcode_state": "PAUSE", "subtask_name": "Basilan"}
    assert auto(real)["imported"] == []
    with ctx.session() as s:
        assert s.get(Spool, spool).remaining_g == 1000.0
    assert len(real.sync_from_printer()["imported"]) == 1  # elle: eski dosya alınabilir


def test_mqtt_job_covers_its_file_but_not_a_later_upload(ctx, real):
    now = utcnow()
    start = now - timedelta(hours=8)
    track_since(ctx, start - timedelta(hours=1))
    with ctx.session() as s:
        job = job_service.create_running_job(s, "Kutu", file_name="Kutu.gcode.3mf", started_at=start)
        job.printer_task, job.status, job.finished_at = "Kutu", "finished", start + timedelta(hours=1)
    FakeFTPS.files = {"/Kutu.gcode.3mf": (start - timedelta(minutes=1), blob())}
    assert auto(real)["imported"] == []
    FakeFTPS.files = {"/Kutu.gcode.3mf": (start + timedelta(hours=3), blob())}
    assert len(auto(real)["imported"]) == 1


def test_deleted_print_is_not_resurrected_by_auto_sync(ctx, real):
    when = utcnow() - timedelta(hours=10)
    track_since(ctx, when - timedelta(days=1))
    FakeFTPS.files = {"/Kutu.gcode.3mf": (when, blob())}
    job_id = auto(real)["imported"][0]
    with ctx.session() as s:
        job_service.delete_job(s, s.get(PrintJob, job_id))
    assert auto(real)["imported"] == []


def test_sync_is_requested_on_start_and_on_mqtt_connect(ctx, real, monkeypatch):
    runs = []
    monkeypatch.setattr(real, "_sync_files", lambda limit, automatic: runs.append(automatic) or {
        "imported": [], "skipped": 0, "message": "", "error": True})
    monkeypatch.setattr(printer_manager.threading, "Thread", _InlineThread)
    real._on_connection_status("connecting", "")
    assert runs == []
    real._on_connection_status("connected", "")
    assert runs == [True]
    monkeypatch.setattr(printer_manager, "BambuMqttClient", lambda *a, **kw: _InlineThread(lambda: None))
    with ctx.session() as s:
        for key in ("printer_ip", "printer_serial", "access_code"):
            settings_service.set_value(s, key, "x")
    real.start()
    assert runs == [True, True]


class _InlineThread:
    def __init__(self, target, args=(), **kw):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)

    def stop(self):
        pass


# ------------------------------------------------------------------ bitişi kaçırılan baskı


def test_finish_seen_on_connect_is_recovered_once(ctx, real, monkeypatch):
    monkeypatch.setattr(printer_manager.threading, "Thread", _InlineThread)
    sent = utcnow() - timedelta(hours=2)
    FakeFTPS.files = {"/Kutu.gcode.3mf": (sent, blob())}
    report = {"print": rep("FINISH", 100, 0, "77", name="Kutu")}
    real.ingest(report)
    real._finish_checked = None  # yeniden bağlanma
    real.ingest(report)
    assert auto(real)["imported"] == []
    (job,) = jobs(ctx)
    assert (job.name, job.status, job.printer_job_id, job.source) == ("Kutu", "finished", "77", "printer")
    assert (job.started_at, job.finished_at) == (sent, sent + timedelta(hours=1))
    assert job.filaments[0].used_g == 50.0


def test_finish_with_new_id_is_recovered_even_if_same_name_exists(ctx, real, monkeypatch):
    monkeypatch.setattr(printer_manager.threading, "Thread", _InlineThread)
    real.ingest({"print": rep("RUNNING", 50, 10, "1")})
    real.ingest({"print": rep("FINISH", 100, 0, "1")})
    assert len(jobs(ctx)) == 1
    real.tracker.reset()
    real.ingest({"print": rep("FINISH", 100, 0, "2")})  # dosyası hiçbir yerde yok
    old, new = jobs(ctx)
    assert new.printer_job_id == "2" and new.needs_assignment and "bilinmiyor" in new.notes


def test_stale_finish_on_first_install_is_not_recorded(ctx, real, monkeypatch):
    monkeypatch.setattr(printer_manager.threading, "Thread", _InlineThread)
    real.ingest({"print": rep("FINISH", 100, 0, "5")})
    assert jobs(ctx) == []
