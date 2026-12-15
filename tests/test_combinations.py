"""Tüm renk / slot kombinasyonları: 1-5 renk, harici makaralı ve harici makarasız.

Her kombinasyon için ayrı ayrı:
  * FINISH: her makaradan kendi gramajı; kullanılmayan makaralara (harici dahil) dokunulmaz
  * FAILED: %40 ile orantılı düşüm
  * ams_mapping yok (elle yüklenen .3mf): materyal + en yakın renk ile doğru slot
  * kısmi eşleşme: bir renk atanmamış kalır, diğerleri düşülür; tek tıkla atanır
  * elektrik kesintisi -> devam: tek kayıt, tek düşüm
  * simülatör uçtan uca (arayüzdeki kombinasyon seçicisiyle aynı yol)
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import AmsSlot, PrintJob, Spool
from app.services import ams as ams_service
from app.services import jobs as job_service
from app.services import settings_service
from app.services.threemf_builder import FilamentSpec, build_3mf
from app.services.threemf_parser import parse_3mf
from tests.conftest import _config

EXT = 254
TRAYS = {0: ("PLA", "161616"), 1: ("PLA", "F5F5F5"), 2: ("PLA", "FF6A13"), 3: ("PETG", "1C1C1C"), EXT: ("PETG", "FF7A1A")}
# Dilimleyicideki renk, AMS'teki renkle birebir aynı olmak zorunda değil
SLICER = {0: ("PLA", "#000000"), 1: ("PLA", "#FFFFFF"), 2: ("PLA", "#FF6A13"), 3: ("PETG", "#000000"), EXT: ("PETG", "#FF7A1A")}
LABEL = {0: "A1", 1: "A2", 2: "A3", 3: "A4", EXT: "Harici"}
GRAMS = [12.4, 8.1, 6.3, 4.7, 5.2]

COMBOS = {
    "1 renk: yalnız Harici": [EXT],
    "2 renk: 1 AMS + Harici": [0, EXT],
    "2 renk: 2 AMS": [0, 1],
    "2 renk: 2 AMS bitişik değil (A1+A3)": [0, 2],
    "3 renk: 2 AMS + Harici": [1, 3, EXT],
    "3 renk: 3 AMS": [0, 1, 2],
    "4 renk: 3 AMS + Harici": [0, 2, 3, EXT],
    "4 renk: 4 AMS": [0, 1, 2, 3],
    "5 renk: 4 AMS + Harici": [0, 1, 2, 3, EXT],
    "karışık sıra: 1. filament Harici": [EXT, 2, 0],
    "aynı renk iki filament -> tek slot": [0, 1, 0],
}
IDS = list(COMBOS)


def specs(trays):
    return [FilamentSpec(type=SLICER[t][0], color=SLICER[t][1], used_g=GRAMS[i]) for i, t in enumerate(trays)]


def expected(trays, fraction=1.0):
    """Tepsi kodu -> o makaradan düşülmesi gereken gramaj (filament başına yuvarlanmış)."""
    out = {t: 0.0 for t in TRAYS}
    for i, t in enumerate(trays):
        out[t] = round(out[t] + round(GRAMS[i] * fraction, 2), 2)
    return out


# ------------------------------------------------------------------ yazıcı veri yolu (manager.ingest)


def ams_report(tray_now=None, empty=False):
    trays = [{"id": str(i)} if empty else {"id": str(i), "tray_type": TRAYS[i][0], "tray_color": TRAYS[i][1] + "FF"}
             for i in range(4)]
    ams = {"ams": [{"id": "0", "tray": trays}]}
    if tray_now is not None:
        ams["tray_now"] = str(tray_now)
    vt = {"id": "254", "tray_type": "", "tray_color": "00000000"} if empty else \
        {"id": "254", "tray_type": TRAYS[EXT][0], "tray_color": TRAYS[EXT][1] + "FF"}
    return {"ams": ams, "vt_tray": vt}


@pytest.fixture
def env(tmp_path):
    app = create_app(_config(tmp_path))
    with TestClient(app) as c:
        ctx = app.state.ctx
        mgr = ctx.manager
        ids = {}
        with ctx.session() as s:
            for t, (mat, col) in TRAYS.items():
                sp = Spool(material=mat, color_hex="#" + col, color_name=LABEL[t], remaining_g=1000.0,
                           initial_weight_g=1000.0, price_per_kg=1000.0)
                s.add(sp)
                s.flush()
                ids[t] = sp.id
        mgr.ingest({"print": {"command": "push_status", "gcode_state": "IDLE", **ams_report()}})
        yield c, ctx, mgr, ids


class Printer:
    """Gerçek yazıcı rapor sırası: project_file(ams_mapping) -> PREPARE -> RUNNING (renk değişimleri)."""

    def __init__(self, ctx, mgr, trays, name="Kombinasyon"):
        self.ctx, self.mgr, self.trays, self.name = ctx, mgr, trays, name
        blob = build_3mf(name, specs(trays))

        def attach(job_id, data):
            with ctx.session() as s:
                job_service.attach_project(s, s.get(PrintJob, job_id), parse_3mf(blob), ctx.config.thumbnails_dir,
                                           settings_service.effective(s, ctx.config))
            mgr.tracker.bind_ams()

        mgr.tracker.on_job_started = attach

    def push(self, state, pct=None, tray_now=None, layer=None, empty=False):
        data = {"command": "push_status", "gcode_state": state, "subtask_name": self.name,
                "gcode_file": "/data/Metadata/plate_1.gcode", **ams_report(tray_now, empty)}
        if pct is not None:
            data["mc_percent"] = pct
        if layer is not None:
            data["layer_num"] = layer
        return self.mgr.ingest({"print": data})

    def start(self, upto=90):
        self.mgr.ingest({"print": {"command": "project_file", "subtask_name": self.name, "use_ams": True,
                                   "param": "Metadata/plate_1.gcode", "ams_mapping": list(self.trays)}})
        self.push("PREPARE", 0, tray_now=255)
        self.push("RUNNING", 0, tray_now=255, layer=0)
        order = list(dict.fromkeys(self.trays))
        steps = [int(10 + 80 * i / len(order)) for i in range(len(order))]
        last, tray = 0, order[0]
        for pct, tray in zip(steps, order):
            if pct > upto:
                break
            self.push("RUNNING", pct, tray_now=tray, layer=pct)
            last = pct
        if upto > last:
            self.push("RUNNING", upto, tray_now=tray, layer=upto)


def job_of(ctx, job_id=None):
    with ctx.session() as s:
        job = s.get(PrintJob, job_id) if job_id else s.query(PrintJob).order_by(PrintJob.id.desc()).first()
        _ = [f.spool_id for f in job.filaments]
        s.expunge_all()
        return job


def remaining(ctx, ids):
    with ctx.session() as s:
        return {t: round(s.get(Spool, i).remaining_g, 2) for t, i in ids.items()}


def assert_deducted(ctx, ids, exp):
    rem = remaining(ctx, ids)
    for t in TRAYS:
        assert rem[t] == pytest.approx(1000.0 - exp[t]), f"{LABEL[t]}: {rem[t]} (beklenen {1000 - exp[t]})"


# ------------------------------------------------------------------ testler


@pytest.mark.parametrize("trays", COMBOS.values(), ids=IDS)
def test_finish_each_spool_its_own_grams_unused_untouched(env, trays):
    c, ctx, mgr, ids = env
    p = Printer(ctx, mgr, trays)
    p.start()
    live = mgr.snapshot()["active_job"]["filaments"]  # canlı kart
    assert [f["ams_slot"] for f in live] == [LABEL[t] for t in trays]
    assert all(f["spool_id"] == ids[t] for f, t in zip(live, trays))
    p.push("FINISH", 100)
    job = job_of(ctx)
    assert job.status == "finished" and job.needs_assignment is False
    assert [f.ams_slot for f in job.filaments] == [LABEL[t] for t in trays]
    assert [f.spool_id for f in job.filaments] == [ids[t] for t in trays]
    assert {f.match_source for f in job.filaments} == {"ams_mapping"}
    assert_deducted(ctx, ids, expected(trays))
    # arayüzün kullandığı API alanları
    body = c.get(f"/api/jobs/{job.id}").json()
    assert [f["is_external"] for f in body["filaments"]] == [t == EXT for t in trays]
    assert body["total_used_g"] == pytest.approx(sum(GRAMS[: len(trays)]))


@pytest.mark.parametrize("trays", COMBOS.values(), ids=IDS)
def test_failed_at_40_percent_proportional_per_spool(env, trays):
    c, ctx, mgr, ids = env
    p = Printer(ctx, mgr, trays)
    p.start(upto=40)
    p.push("FAILED", 40)
    job = job_of(ctx)
    assert (job.status, job.progress) == ("failed", 40.0)
    assert_deducted(ctx, ids, expected(trays, 0.4))


@pytest.mark.parametrize("trays", COMBOS.values(), ids=IDS)
def test_upload_without_mapping_matches_by_material_and_color(env, trays):
    c, ctx, mgr, ids = env
    blob = build_3mf("Elle Yüklenen", specs(trays))
    r = c.post("/api/upload", files={"file": ("x.gcode.3mf", blob, "application/octet-stream")})
    assert r.status_code == 201, r.text
    job = r.json()
    assert [f["ams_slot"] for f in job["filaments"]] == [LABEL[t] for t in trays]
    assert [f["spool_id"] for f in job["filaments"]] == [ids[t] for t in trays]
    assert job["needs_assignment"] is False
    assert_deducted(ctx, ids, expected(trays))


@pytest.mark.parametrize("trays", COMBOS.values(), ids=IDS)
def test_one_color_unmatched_others_deducted_then_one_click(env, trays):
    """Kombinasyonun son rengi envanterde yok (makara arşivlendi): yalnız o satır Atanmamış."""
    c, ctx, mgr, ids = env
    missing = trays[-1]
    with ctx.session() as s:
        s.get(Spool, ids[missing]).status = "archived"
        slot = s.query(AmsSlot).filter(*(
            (AmsSlot.ams_id == 255, AmsSlot.tray_id == 0) if missing == EXT
            else (AmsSlot.ams_id == 0, AmsSlot.tray_id == missing))).one()
        ams_service.assign_slot(s, slot, None)
    p = Printer(ctx, mgr, trays)
    p.start()
    p.push("FINISH", 100)
    job = job_of(ctx)
    exp = expected(trays)
    unassigned = [f for f in job.filaments if f.is_unassigned]
    assert job.needs_assignment is True
    assert [f.ams_slot for f in unassigned] == [LABEL[t] for t in trays if t == missing]
    rem = remaining(ctx, ids)
    for t in TRAYS:
        want = 1000.0 if t == missing else 1000.0 - exp[t]
        assert rem[t] == pytest.approx(want), LABEL[t]

    # kullanıcı yeni makara ekler, her atanmamış satırı tek tıkla atar
    new = c.post("/api/spools", json={"material": TRAYS[missing][0], "color_hex": "#" + TRAYS[missing][1]}).json()
    for f in unassigned:
        r = c.post(f"/api/jobs/{job.id}/filaments/{f.id}/assign", json={"spool_id": new["id"]})
        assert r.status_code == 200, r.text
    assert r.json()["needs_assignment"] is False
    assert c.get(f"/api/spools/{new['id']}").json()["remaining_g"] == pytest.approx(1000.0 - exp[missing])


@pytest.mark.parametrize("trays", COMBOS.values(), ids=IDS)
def test_power_loss_resume_single_record_single_deduction(env, trays):
    c, ctx, mgr, ids = env
    p = Printer(ctx, mgr, trays)
    p.start(upto=45)
    job_id = mgr.tracker.active_job_id
    p.push("IDLE", 0, tray_now=255, empty=True)  # elektrik geldi: AMS boş, IDLE %0
    p.push("PAUSE", 0, tray_now=255)  # kurtarma ekranı
    p.push("PAUSE", 45, tray_now=255)
    assert "job_resumed" in p.push("RUNNING", 45, tray_now=trays[-1], layer=45)
    assert mgr.tracker.active_job_id == job_id
    p.push("RUNNING", 99, tray_now=trays[0], layer=99)
    p.push("FINISH", 100)
    with ctx.session() as s:
        assert s.query(PrintJob).count() == 1
    job = job_of(ctx)
    assert [f.spool_id for f in job.filaments] == [ids[t] for t in trays]
    assert_deducted(ctx, ids, expected(trays))


@pytest.mark.parametrize("trays", COMBOS.values(), ids=IDS)
def test_power_loss_cancel_proportional(env, trays):
    c, ctx, mgr, ids = env
    p = Printer(ctx, mgr, trays)
    p.start(upto=45)
    p.push("IDLE", 0, tray_now=255, empty=True)
    p.push("PAUSE", 0, tray_now=255)
    p.push("FAILED", 0)
    with ctx.session() as s:
        assert s.query(PrintJob).count() == 1
    assert job_of(ctx).progress == 45.0
    assert_deducted(ctx, ids, expected(trays, 0.45))


# ------------------------------------------------------------------ simülatör (arayüz seçicisi)

UI_COMBOS = [(0, True), (1, True), (2, False), (2, True), (3, False), (3, True), (4, False), (4, True)]


def _wait(pred, timeout=15.0):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.1)
    return None


@pytest.mark.parametrize("ams,external", UI_COMBOS, ids=[f"{a}AMS{'+Harici' if e else ''}" for a, e in UI_COMBOS])
def test_simulator_combo_end_to_end(tmp_path, ams, external):
    app = create_app(_config(tmp_path, seed_sample_data=True, start_services=True))
    with TestClient(app) as c:
        sim = app.state.ctx.manager.simulator
        assert _wait(lambda: c.get("/api/ams").json()["units"])
        before = {s["id"]: s["remaining_g"] for s in c.get("/api/spools?status=all").json()}
        sim._prepare_seconds = 0.2
        info = sim.start_multicolor_print(run_seconds=1.5, ams_count=ams, external=external, shuffle=True)
        n = ams + (1 if external else 0)
        assert len(info["filaments"]) == n
        assert (254 in info["ams_mapping"]) == external

        def done():
            js = [j for j in c.get("/api/jobs?status=finished").json() if j["name"] == info["name"]]
            return js[0] if js and len(js[0]["filaments"]) == n else None

        job = _wait(done)
        assert job is not None, "baskı tamamlanmadı"
        labels = [LABEL[t] for t in info["ams_mapping"]]
        assert [f["ams_slot"] for f in job["filaments"]] == labels
        assert job["needs_assignment"] is False
        after = {s["id"]: s["remaining_g"] for s in c.get("/api/spools?status=all").json()}
        used = {}
        for f, spec in zip(job["filaments"], info["filaments"]):
            assert f["deducted_g"] == pytest.approx(spec["used_g"])
            used[f["spool_id"]] = used.get(f["spool_id"], 0) + f["deducted_g"]
        for sid in before:
            assert before[sid] - after[sid] == pytest.approx(used.get(sid, 0.0), abs=0.01), \
                "kullanılmayan makaradan düşüm olmamalı"
