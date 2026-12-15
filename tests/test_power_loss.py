"""Çok renkli baskıda elektrik kesintisi ve olası başa gelebilecek durumlar.

Elektrik kesilince yazıcı (ve çoğu zaman bilgisayar) kapanır. Elektrik gelince yazıcı:
  * kurtarma ekranından kaldığı yerden devam edebilir (Power Loss Recovery),
  * kullanıcı devam etmezse baskıyı iptal edebilir (FAILED),
  * hiç kurtarma sunmadan boşta (IDLE) açılabilir.
Açılırken yazıcı bir an IDLE / %0 bildirebilir, AMS tepsilerini boş gösterebilir, kimliksiz
(LAN) baskılarda subtask_id göndermeyebilir. Hiçbir durumda gramaj iki kez düşülmemeli,
5 rengin her biri kendi makarasından düşülmeli.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import AmsSlot, PrintJob, Spool
from app.services import ams as ams_service
from app.services import jobs as job_service
from app.services import settings_service
from app.services.print_tracker import RESUMED_NOTE, PrintTracker
from app.services.threemf_builder import FilamentSpec, build_3mf
from app.services.threemf_parser import parse_3mf
from tests.conftest import _config

NAME = "Renkli Vazo"
TRAYS = [("PLA", "161616"), ("PLA", "F5F5F5"), ("PLA", "FF6A13"), ("PETG", "1C1C1C")]
EXTERNAL = ("PETG", "FF7A1A")
FIVE = [
    FilamentSpec(type="PLA", color="#000000", used_g=12.4),
    FilamentSpec(type="PLA", color="#FFFFFF", used_g=8.1),
    FilamentSpec(type="PLA", color="#FF6A13", used_g=6.3),
    FilamentSpec(type="PETG", color="#000000", used_g=4.7),
    FilamentSpec(type="PETG", color="#FF7A1A", used_g=5.2),
]
BLOB = build_3mf(NAME, FIVE)
SLOTS = ["A1", "A2", "A3", "A4", "Harici"]


# ------------------------------------------------------------------ yardımcılar


def ams_report(empty=False, tray_now=None):
    trays = [{"id": str(i)} if empty else {"id": str(i), "tray_type": t, "tray_color": c + "FF"}
             for i, (t, c) in enumerate(TRAYS)]
    ams = {"ams": [{"id": "0", "tray": trays}]}
    if tray_now is not None:
        ams["tray_now"] = str(tray_now)
    vt = {"id": "254", "tray_type": "", "tray_color": "00000000"} if empty else \
        {"id": "254", "tray_type": EXTERNAL[0], "tray_color": EXTERNAL[1] + "FF"}
    return {"ams": ams, "vt_tray": vt}


def push(mgr, state, pct=None, tray_now=None, layer=None, empty_ams=False, **extra):
    data = {"command": "push_status", "gcode_state": state, "subtask_name": NAME,
            "gcode_file": "/data/Metadata/plate_1.gcode", **ams_report(empty_ams, tray_now), **extra}
    if pct is not None:
        data["mc_percent"] = pct
    if layer is not None:
        data["layer_num"] = layer
    return mgr.ingest({"print": data})


@pytest.fixture
def app_client(tmp_path):
    app = create_app(_config(tmp_path))
    with TestClient(app) as c:
        yield c


@pytest.fixture
def setup(app_client):
    """5 makara envanterde, AMS + harici makara yazıcıdan bildirildi; 3MF ekleme bağlanmış yönetici."""
    ctx = app_client.app.state.ctx
    mgr = ctx.manager
    ids = []
    with ctx.session() as s:
        for t, c in [*TRAYS, EXTERNAL]:
            sp = Spool(material=t, color_hex="#" + c, color_name="x", remaining_g=1000.0, initial_weight_g=1000.0)
            s.add(sp)
            s.flush()
            ids.append(sp.id)
    mgr.ingest({"print": {"command": "push_status", "gcode_state": "IDLE", **ams_report()}})

    def attach(job_id, data):  # gerçek yazıcıda FTPS'ten indirilen 3MF
        with ctx.session() as s:
            job_service.attach_project(s, s.get(PrintJob, job_id), parse_3mf(BLOB), ctx.config.thumbnails_dir,
                                       settings_service.effective(s, ctx.config))
        mgr.tracker.bind_ams()

    mgr.tracker.on_job_started = attach
    return ctx, mgr, ids


def start_print(mgr, upto=50, **extra):
    """Baskı komutu yankısı (ams_mapping) + ısınma + renk değişimleriyle `upto` yüzdesine kadar."""
    mgr.ingest({"print": {"command": "project_file", "subtask_name": NAME, "param": "Metadata/plate_1.gcode",
                          "ams_mapping": [0, 1, 2, 3, 254], "use_ams": True}})
    push(mgr, "PREPARE", 0, tray_now=255, **extra)
    push(mgr, "RUNNING", 0, tray_now=255, layer=0, **extra)
    for pct, tray in ((10, 0), (20, 1), (30, 2), (40, 3), (50, 254), (60, 0), (70, 1)):
        if pct > upto:
            break
        push(mgr, "RUNNING", pct, tray_now=tray, layer=pct, **extra)


def jobs(ctx):
    with ctx.session() as s:
        out = s.query(PrintJob).order_by(PrintJob.id).all()
        for j in out:
            _ = [f.spool_id for f in j.filaments]
        s.expunge_all()
        return out


def remaining(ctx, ids):
    with ctx.session() as s:
        return [round(s.get(Spool, i).remaining_g, 2) for i in ids]


def expect_deducted(ctx, ids, fraction):
    assert remaining(ctx, ids) == [pytest.approx(1000.0 - round(f.used_g * fraction, 2)) for f in FIVE]


def power_cut_and_boot(mgr, pct):
    """Elektrik gelir: AMS bir an boş, IDLE %0; sonra AMS okunur, kurtarma ekranı PAUSE (%0, sonra %pct)."""
    push(mgr, "IDLE", 0, tray_now=255, empty_ams=True)
    push(mgr, "PAUSE", 0, tray_now=255)
    push(mgr, "PAUSE", pct, tray_now=255)


# ------------------------------------------------------------------ elektrik kesintisi: 3 sonuç


def test_power_loss_then_printer_resumes_same_record_no_double_deduction(setup):
    ctx, mgr, ids = setup
    start_print(mgr, upto=50)
    job_id = mgr.tracker.active_job_id
    power_cut_and_boot(mgr, 50)
    # açılıştaki IDLE baskıyı %50'de kapatmış olabilir (orantılı düşüm) ...
    assert jobs(ctx)[0].status == "failed"
    expect_deducted(ctx, ids, 0.5)

    events = push(mgr, "RUNNING", 50, tray_now=254, layer=50)
    assert "job_resumed" in events and "job_started" not in events
    assert mgr.tracker.active_job_id == job_id
    # ... devam edince kayıt yeniden açılır ve düşüm iade edilir
    assert [j.status for j in jobs(ctx)] == ["running"]
    assert remaining(ctx, ids) == [1000.0] * 5

    for pct, tray in ((80, 2), (99, 3)):
        push(mgr, "RUNNING", pct, tray_now=tray, layer=pct)
    push(mgr, "FINISH", 100)
    all_jobs = jobs(ctx)
    assert len(all_jobs) == 1  # yeni kayıt açılmadı
    job = all_jobs[0]
    assert (job.status, job.progress, job.needs_assignment) == ("finished", 100.0, False)
    assert [f.ams_slot for f in job.filaments] == SLOTS
    assert [f.spool_id for f in job.filaments] == ids
    assert RESUMED_NOTE in job.notes
    expect_deducted(ctx, ids, 1.0)  # her makaradan tam bir kez


def test_power_loss_then_user_cancels(setup):
    ctx, mgr, ids = setup
    start_print(mgr, upto=40)
    power_cut_and_boot(mgr, 40)
    push(mgr, "FAILED", 0)  # kurtarmada "iptal": yüzde 0 gelse de son yüzde (%40) esas
    all_jobs = jobs(ctx)
    assert len(all_jobs) == 1
    job = all_jobs[0]
    assert (job.status, job.progress) == ("failed", 40.0)
    assert [f.spool_id for f in job.filaments] == ids  # AMS bir an boş görünse de makaralar korundu
    expect_deducted(ctx, ids, 0.4)
    push(mgr, "IDLE", 0)
    assert len(jobs(ctx)) == 1


def test_power_loss_without_recovery_stays_failed(setup):
    ctx, mgr, ids = setup
    start_print(mgr, upto=60)
    push(mgr, "IDLE", 0, tray_now=255, empty_ams=True)
    push(mgr, "IDLE", 0, tray_now=255)
    job = jobs(ctx)[0]
    assert (job.status, job.progress) == ("failed", 60.0)
    expect_deducted(ctx, ids, 0.6)
    assert job.needs_assignment is False


def test_pause_reporting_zero_percent_does_not_reset_progress(setup):
    """Kurtarma ekranında %0 gelir, sonra yazıcı doğrudan FAILED olur: ilerleme %0'a düşmemeli."""
    ctx, mgr, ids = setup
    start_print(mgr, upto=70)
    push(mgr, "PAUSE", 0, tray_now=255)
    assert jobs(ctx)[0].progress == 70.0
    push(mgr, "FAILED", 0)
    expect_deducted(ctx, ids, 0.7)


def test_resume_after_explicit_failed_report(setup):
    """Bazı firmware'ler açılışta FAILED bildirip sonra devam ediyor: yine tek kayıt, tek düşüm."""
    ctx, mgr, ids = setup
    start_print(mgr, upto=30)
    push(mgr, "FAILED", 30)
    expect_deducted(ctx, ids, 0.3)
    assert "job_resumed" in push(mgr, "RUNNING", 31, tray_now=2, layer=31)
    push(mgr, "FINISH", 100)
    assert len(jobs(ctx)) == 1
    expect_deducted(ctx, ids, 1.0)


def test_assumed_finished_at_97_then_resumes(setup):
    """%97'de kesinti -> IDLE: %95 kuralıyla 'tamamlandı' sayılır; yazıcı devam ederse çift düşüm olmaz."""
    ctx, mgr, ids = setup
    start_print(mgr, upto=70)
    push(mgr, "RUNNING", 97, tray_now=0, layer=190)
    push(mgr, "IDLE", 0, empty_ams=True)
    assert jobs(ctx)[0].status == "finished"
    expect_deducted(ctx, ids, 1.0)
    assert "job_resumed" in push(mgr, "RUNNING", 97, tray_now=0, layer=190)
    push(mgr, "FINISH", 100)
    assert len(jobs(ctx)) == 1
    expect_deducted(ctx, ids, 1.0)


# ------------------------------------------------------------------ yeniden açılmaması gerekenler


def test_reprint_after_cancel_is_a_new_record(setup):
    """İptal sonrası aynı dosya baştan basılırsa (%0'dan) eski kayıt açılmaz, yeni kayıt olur."""
    ctx, mgr, ids = setup
    start_print(mgr, upto=40)
    push(mgr, "FAILED", 40)
    start_print(mgr, upto=20)
    all_jobs = jobs(ctx)
    assert [j.status for j in all_jobs] == ["failed", "running"]
    push(mgr, "FINISH", 100)
    # ilk baskı %40, ikinci tam: toplam 1.4 kat
    expect_deducted(ctx, ids, 1.4)


def test_finished_print_is_never_reopened(setup):
    ctx, mgr, ids = setup
    start_print(mgr, upto=70)
    push(mgr, "FINISH", 100)
    push(mgr, "RUNNING", 50, tray_now=0, layer=50)  # aynı ad, ortadan (ör. eski rapor): yeni kayıt
    assert [j.status for j in jobs(ctx)][0] == "finished"
    assert jobs(ctx)[0].closed_by == "printer"


def test_different_print_id_is_not_resumed(ctx, make_spool):
    t = PrintTracker(ctx.session_factory, ctx.config)
    t.process({"gcode_state": "RUNNING", "mc_percent": 40, "subtask_name": NAME, "subtask_id": "111"})
    t.process({"gcode_state": "FAILED", "mc_percent": 40, "subtask_name": NAME, "subtask_id": "111"})
    ev = t.process({"gcode_state": "RUNNING", "mc_percent": 41, "subtask_name": NAME, "subtask_id": "222"})
    assert "job_started" in ev and "job_resumed" not in ev
    with ctx.session() as s:
        assert s.query(PrintJob).count() == 2


def test_resume_window_expires(ctx):
    now = [datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)]
    t = PrintTracker(ctx.session_factory, ctx.config, clock=lambda: now[0])
    t.process({"gcode_state": "RUNNING", "mc_percent": 40, "subtask_name": NAME})
    t.process({"gcode_state": "FAILED", "mc_percent": 40, "subtask_name": NAME})
    now[0] += timedelta(hours=30)
    ev = t.process({"gcode_state": "RUNNING", "mc_percent": 40, "subtask_name": NAME})
    assert "job_started" in ev


# ------------------------------------------------------------------ uzun kesinti / uygulama da kapandı


def test_long_outage_with_same_print_id_continues_same_job(ctx):
    now = [datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)]
    t = PrintTracker(ctx.session_factory, ctx.config, clock=lambda: now[0])
    base = {"subtask_name": NAME, "subtask_id": "555"}
    t.process({**base, "gcode_state": "RUNNING", "mc_percent": 45, "mc_remaining_time": 60})
    job_id = t.active_job_id
    now[0] += timedelta(hours=3)  # 3 saat elektrik yok, rapor yok
    t.process({**base, "gcode_state": "PAUSE", "mc_percent": 0})
    ev = t.process({**base, "gcode_state": "RUNNING", "mc_percent": 45, "mc_remaining_time": 55})
    assert t.active_job_id == job_id and "job_started" not in ev
    with ctx.session() as s:
        job = s.get(PrintJob, job_id)
        assert job.status == "running" and job.progress == 45.0
        # beklenen bitiş, kesinti sonrası yeni kalan süreye göre güncellendi
        assert job.expected_end_at == now[0] + timedelta(minutes=55)


def test_long_outage_idless_pause_zero_is_not_a_new_print(ctx):
    """Kimliksiz (LAN) baskı, uzun kesinti: kurtarma ekranındaki %0 'başka baskı' sanılmamalı."""
    now = [datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)]
    t = PrintTracker(ctx.session_factory, ctx.config, clock=lambda: now[0])
    t.process({"subtask_name": NAME, "gcode_state": "RUNNING", "mc_percent": 45})
    job_id = t.active_job_id
    now[0] += timedelta(hours=2)
    t.process({"subtask_name": NAME, "gcode_state": "PAUSE", "mc_percent": 0})
    assert t.active_job_id == job_id and t.last_percent == 45.0
    t.process({"subtask_name": NAME, "gcode_state": "RUNNING", "mc_percent": 45})
    t.process({"subtask_name": NAME, "gcode_state": "FINISH", "mc_percent": 100})
    with ctx.session() as s:
        assert s.query(PrintJob).count() == 1
        assert s.get(PrintJob, job_id).status == "finished"


def test_app_restart_keeps_printer_mapping_for_all_five_colors(ctx, make_spool):
    """Bilgisayar da kapandı: uygulama baskı ortasında yeniden açılır, bellekteki ams_mapping kaybolur.

    Yeniden açıldıktan sonra yalnızca A3/A4/Harici aktif görülse bile siyah PLA A1'den düşülmeli
    (tepsi tahminine göre A3 turuncuya kaymamalı).
    """
    ids = [make_spool(t, "#" + c) for t, c in [*TRAYS, EXTERNAL]]
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, i, t, "#" + c) for i, (t, c) in enumerate(TRAYS)]
                               + [(255, 0, EXTERNAL[0], "#" + EXTERNAL[1])], tolerance=20)

    def attach(job_id, data):
        with ctx.session() as s:
            job_service.attach_project(s, s.get(PrintJob, job_id), parse_3mf(BLOB), ctx.config.thumbnails_dir,
                                       settings_service.effective(s, ctx.config))

    ams = {"ams": [{"id": "0", "tray": []}]}
    t1 = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    t1.process({"subtask_name": NAME, "gcode_state": "RUNNING", "mc_percent": 5, "layer_num": 2,
                "ams": {**ams, "tray_now": "0"}, "ams_mapping": [0, 1, 2, 3, 254]})
    t1.bind_ams()
    job_id = t1.active_job_id

    t2 = PrintTracker(ctx.session_factory, ctx.config)  # elektrik geldi, uygulama yeniden başladı
    assert t2.active_job_id == job_id
    assert t2.ams_mapping == [(0, 0), (0, 1), (0, 2), (0, 3), (255, 0)]
    for pct, tray in ((60, "2"), (70, "3"), (80, "254")):
        t2.process({"subtask_name": NAME, "gcode_state": "RUNNING", "mc_percent": pct, "layer_num": pct,
                    "ams": {**ams, "tray_now": tray}})
    t2.process({"subtask_name": NAME, "gcode_state": "FINISH", "mc_percent": 100, "ams": ams})
    with ctx.session() as s:
        job = s.get(PrintJob, job_id)
        assert [f.ams_slot for f in job.filaments] == SLOTS
        assert [f.spool_id for f in job.filaments] == ids
        assert [round(s.get(Spool, i).remaining_g, 2) for i in ids] == [pytest.approx(1000 - f.used_g) for f in FIVE]


def test_restart_without_mapping_tray_guess_does_not_override_mapping(ctx, make_spool):
    """Eski kayıt (JSON yok) için de: ams_mapping ile bağlanmış satır, tepsi tahminiyle ezilmez."""
    ids = [make_spool(t, "#" + c) for t, c in TRAYS]
    with ctx.session() as s:
        ams_service.sync_trays(s, [(0, i, t, "#" + c) for i, (t, c) in enumerate(TRAYS)], tolerance=20)
    blob = build_3mf("İki", [FilamentSpec(type="PLA", color="#000000", used_g=10), FilamentSpec(type="PLA", color="#FF6A13", used_g=5)])

    def attach(job_id, data):
        with ctx.session() as s:
            job_service.attach_project(s, s.get(PrintJob, job_id), parse_3mf(blob), ctx.config.thumbnails_dir,
                                       settings_service.effective(s, ctx.config))

    t = PrintTracker(ctx.session_factory, ctx.config, on_job_started=attach)
    t.process({"subtask_name": "İki", "gcode_state": "RUNNING", "mc_percent": 5, "layer_num": 2,
               "ams": {"ams": [{"id": "0"}], "tray_now": "0"}, "ams_mapping": [0, 2]})
    t.bind_ams()
    with ctx.session() as s:
        s.get(PrintJob, t.active_job_id).ams_mapping_json = ""  # eski sürümden kalan kayıt
    t.ams_mapping = []
    t.trays_used = [(0, 2)]  # yalnızca turuncu (A3) görüldü
    t.bind_ams()
    with ctx.session() as s:
        job = s.get(PrintJob, t.active_job_id)
        assert [(f.ams_slot, f.spool_id, f.match_source) for f in job.filaments] == [
            ("A1", ids[0], "ams_mapping"), ("A3", ids[2], "ams_mapping")]


# ------------------------------------------------------------------ AMS açılışta boş görünür


def test_manual_slot_choice_survives_transient_empty_ams(app_client):
    ctx = app_client.app.state.ctx
    mgr = ctx.manager
    a = app_client.post("/api/spools", json={"material": "PLA", "color_hex": "#161616", "color_name": "Siyah A"}).json()
    b = app_client.post("/api/spools", json={"material": "PLA", "color_hex": "#121212", "color_name": "Siyah B"}).json()
    mgr.ingest({"print": {"command": "push_status", "ams": {"ams": [{"id": "0", "tray": [
        {"id": "0", "tray_type": "PLA", "tray_color": "000000FF"}]}]}}})
    assert app_client.get("/api/ams").json()["units"][0]["slots"][0]["match_status"] == "choose"
    app_client.post("/api/ams/0/0/assign", json={"spool_id": b["id"]})

    # elektrik kesintisi sonrası açılış: tepsi bir an boş, sonra aynı tür + renk
    mgr.ingest({"print": {"command": "push_status", "ams": {"ams": [{"id": "0", "tray": [{"id": "0"}]}]}}})
    assert app_client.get("/api/ams").json()["units"][0]["slots"][0]["spool"] is None
    mgr.ingest({"print": {"command": "push_status", "ams": {"ams": [{"id": "0", "tray": [
        {"id": "0", "tray_type": "PLA", "tray_color": "000000FF"}]}]}}})
    slot = app_client.get("/api/ams").json()["units"][0]["slots"][0]
    assert slot["spool"]["id"] == b["id"] and slot["match_status"] == "manual"

    # farklı renk takılırsa eski seçim geri gelmez, normal eşleştirme yapılır
    mgr.ingest({"print": {"command": "push_status", "ams": {"ams": [{"id": "0", "tray": [{"id": "0"}]}]}}})
    mgr.ingest({"print": {"command": "push_status", "ams": {"ams": [{"id": "0", "tray": [
        {"id": "0", "tray_type": "PLA", "tray_color": "F5F5F5FF"}]}]}}})
    assert app_client.get("/api/ams").json()["units"][0]["slots"][0]["match_status"] == "nomatch"
    assert a["id"]


# ------------------------------------------------------------------ simülatör: uçtan uca


def _wait(pred, timeout=15.0):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.1)
    return None


@pytest.mark.parametrize("outcome,fraction_check", [("resume", "full"), ("cancel", "partial"), ("idle", "partial")])
def test_simulator_power_loss_five_colors(tmp_path, outcome, fraction_check):
    app = create_app(_config(tmp_path, seed_sample_data=True, start_services=True))
    with TestClient(app) as c:
        mgr = app.state.ctx.manager
        sim = mgr.simulator
        assert _wait(lambda: c.get("/api/ams").json()["units"])
        before = {s["id"]: s["remaining_g"] for s in c.get("/api/spools?status=all").json()}
        sim._prepare_seconds = 0.2
        info = sim.start_multicolor_print(run_seconds=4.0)
        assert _wait(lambda: sim.gcode_state == "RUNNING" and sim.percent >= 30, timeout=6)
        r = c.post(f"/api/sim/power-loss?outcome={outcome}")
        assert r.status_code == 200, r.text
        cut_pct = r.json()["percent"]
        assert c.post("/api/sim/start-multicolor").status_code == 409  # kesinti sürerken yeni baskı yok
        assert _wait(lambda: c.get("/api/status").json()["connection"] == "disconnected", timeout=3)

        def closed():
            js = [j for j in c.get("/api/jobs").json() if j["name"] == info["name"]]
            if outcome == "resume":
                return js if js and js[0]["status"] == "finished" else None
            return js if js and js[0]["status"] == "failed" and not sim.busy else None

        js = _wait(closed, timeout=20)
        assert js, f"{outcome}: baskı kapanmadı"
        assert len(js) == 1, "kesinti sonrası ikinci kayıt açılmamalı"
        job = js[0]
        assert [f["ams_slot"] for f in job["filaments"]] == ["A1", "A2", "A3", "A4", "Harici"]
        assert all(f["spool_id"] for f in job["filaments"]) and job["needs_assignment"] is False
        after = {s["id"]: s["remaining_g"] for s in c.get("/api/spools?status=all").json()}
        for f, spec in zip(job["filaments"], info["filaments"]):
            expected = spec["used_g"] if fraction_check == "full" else round(spec["used_g"] * cut_pct / 100, 2)
            assert f["deducted_g"] == pytest.approx(expected, abs=0.02)
            assert before[f["spool_id"]] - after[f["spool_id"]] == pytest.approx(expected, abs=0.02)
        if outcome == "resume":
            assert RESUMED_NOTE in job["notes"]
        else:
            assert job["progress"] == pytest.approx(cut_pct)
        assert c.get("/api/status").json()["connection"] == "simulation"
