"""Temel CRUD ve uç nokta testleri."""
from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.threemf_builder import FilamentSpec, build_3mf

from .conftest import _config


def test_index_and_static(client):
    r = client.get("/")
    assert r.status_code == 200 and "bambuApp" in r.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/api/health").json()["ok"] is True


def test_spool_crud(client):
    r = client.post("/api/spools", json={
        "brand": "Elegoo", "material": "pla", "color_name": "Kırmızı", "color_hex": "c12e1f",
        "initial_weight_g": 1000, "price_per_kg": 700,
    })
    assert r.status_code == 201, r.text
    sp = r.json()
    assert sp["material"] == "PLA" and sp["color_hex"] == "#C12E1F"
    assert sp["remaining_g"] == 1000 and sp["remaining_pct"] == 100 and sp["is_critical"] is False
    sid = sp["id"]

    assert client.get(f"/api/spools/{sid}").json()["brand"] == "Elegoo"
    assert len(client.get("/api/spools").json()) == 1
    assert client.get("/api/spools?material=PETG").json() == []
    assert len(client.get("/api/spools?q=kırmızı").json()) == 1

    r = client.put(f"/api/spools/{sid}", json={"remaining_g": 120, "notes": "az kaldı"})
    assert r.status_code == 200
    assert r.json()["is_critical"] is True and r.json()["notes"] == "az kaldı"

    r = client.post(f"/api/spools/{sid}/adjust", json={"delta_g": -20})
    assert r.json()["remaining_g"] == 100
    r = client.post(f"/api/spools/{sid}/adjust", json={"delta_g": -500})
    assert r.json()["remaining_g"] == 0  # negatife düşmez
    r = client.post(f"/api/spools/{sid}/adjust", json={"delta_g": 50})
    assert r.json()["remaining_g"] == 50

    r = client.post(f"/api/spools/{sid}/mark-empty")
    assert r.json()["status"] == "empty" and r.json()["remaining_g"] == 0
    assert client.get("/api/spools?status=active").json() == []
    assert len(client.get("/api/spools?status=all").json()) == 1

    assert client.delete(f"/api/spools/{sid}").status_code == 204
    assert client.get(f"/api/spools/{sid}").status_code == 404


def test_spool_validation(client):
    assert client.post("/api/spools", json={"material": "Ahşap"}).status_code == 422
    assert client.post("/api/spools", json={"initial_weight_g": -5}).status_code == 422
    assert client.post("/api/spools", json={"status": "kayıp"}).status_code == 422
    assert client.put("/api/spools/999", json={"brand": "x"}).status_code == 404


def test_manual_job_and_delete_with_refund(client):
    sp = client.post("/api/spools", json={"material": "PETG", "color_hex": "#000000", "price_per_kg": 800}).json()
    r = client.post("/api/jobs", json={
        "name": "Manuel Test", "status": "finished", "duration_min": 90,
        "filaments": [{"spool_id": sp["id"], "used_g": 25}],
    })
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["total_used_g"] == 25 and job["filament_cost"] == 20.0
    assert job["electricity_cost"] > 0 and job["duration_s"] == 5400
    assert client.get(f"/api/spools/{sp['id']}").json()["remaining_g"] == 975

    r = client.put(f"/api/jobs/{job['id']}", json={"name": "Yeni Ad", "notes": "not"})
    assert r.json()["name"] == "Yeni Ad"
    assert len(client.get("/api/jobs?q=yeni").json()) == 1
    assert len(client.get("/api/jobs?status=finished").json()) == 1
    assert client.get("/api/jobs?status=failed").json() == []

    assert client.delete(f"/api/jobs/{job['id']}?refund=false").status_code == 204
    assert client.get(f"/api/spools/{sp['id']}").json()["remaining_g"] == 975
    assert client.get(f"/api/jobs/{job['id']}").status_code == 404


def test_job_status_change_recomputes_grams(client):
    sp = client.post("/api/spools", json={"material": "PLA", "color_hex": "#FFFFFF"}).json()
    blob = build_3mf("Vazo", [FilamentSpec(type="PLA", color="#FFFFFF", used_g=80)])
    job = client.post("/api/upload", files={"file": ("Vazo.gcode.3mf", blob, "application/octet-stream")}).json()
    assert client.get(f"/api/spools/{sp['id']}").json()["remaining_g"] == 920
    r = client.put(f"/api/jobs/{job['id']}", json={"status": "failed", "progress": 25})
    assert r.json()["status"] == "failed" and r.json()["total_used_g"] == 20
    assert client.get(f"/api/spools/{sp['id']}").json()["remaining_g"] == 980


def test_upload_3mf(client):
    sp = client.post("/api/spools", json={"material": "PLA", "color_hex": "#1E5AC8", "price_per_kg": 900}).json()
    blob = build_3mf("Saksı", [FilamentSpec(type="PLA", color="#1E5AC8", used_g=40)], prediction_s=7200)
    r = client.post("/api/upload", files={"file": ("Saksı.gcode.3mf", blob, "application/octet-stream")})
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["name"] == "Saksı" and job["status"] == "finished" and job["source"] == "upload"
    assert job["needs_assignment"] is False
    assert job["thumbnail"].endswith(".png")
    assert client.get(f"/thumbnails/{job['thumbnail']}").status_code == 200
    assert job["thumbnail_url"] == f"/thumbnails/{job['thumbnail']}?v={job['id']}"  # önbellek kırıcı
    assert client.get(job["thumbnail_url"]).status_code == 200
    assert job["filaments"][0]["spool_id"] == sp["id"]
    assert job["filament_cost"] == 36.0
    assert client.get(f"/api/spools/{sp['id']}").json()["remaining_g"] == 960

    bad = client.post("/api/upload", files={"file": ("x.3mf", b"bozuk", "application/octet-stream")})
    assert bad.status_code == 422
    wrong = client.post("/api/upload", files={"file": ("x.stl", b"solid", "application/octet-stream")})
    assert wrong.status_code == 400


def test_stats(client):
    client.post("/api/spools", json={"material": "PLA", "color_hex": "#000000", "remaining_g": 100})
    client.post("/api/jobs", json={"name": "A", "duration_min": 60, "filaments": [{"spool_id": 1, "used_g": 10}]})
    client.post("/api/jobs", json={"name": "B", "status": "failed", "progress": 50, "duration_min": 30})
    s = client.get("/api/stats/summary").json()
    assert s["total_prints"] == 2 and s["finished_prints"] == 1 and s["failed_prints"] == 1
    assert s["total_filament_g"] == 10 and s["total_hours"] == 1.5
    assert s["critical_spools"] == 1
    c = client.get("/api/stats/charts").json()
    assert len(c["labels"]) == 12 and c["monthly_grams"][-1] == 10
    assert c["material_labels"] == ["PLA"] and c["success"] == 1 and c["failed"] == 1


def test_settings_and_backups(client):
    s = client.get("/api/settings").json()
    assert s["simulation_mode"] is True and s["has_credentials"] is False
    r = client.put("/api/settings", json={"electricity_price": 4.25, "printer_power_w": 150, "simulation_mode": False})
    body = r.json()
    assert body["electricity_price"] == 4.25 and body["printer_power_w"] == 150
    assert body["simulation_mode"] is True  # bilgi yokken gerçek moda geçilemez
    assert body["notice"]
    r = client.put("/api/settings", json={"printer_ip": "192.168.1.50", "printer_serial": "01P00A123", "access_code": "12345678"})
    body = r.json()
    assert body["access_code_set"] is True and "12345678" not in json.dumps(body)
    j = client.get("/api/backup/json")
    assert j.status_code == 200 and "attachment" in j.headers["content-disposition"]
    assert "12345678" not in j.text
    db = client.get("/api/backup/sqlite")
    assert db.status_code == 200 and db.content[:15] == b"SQLite format 3"


def test_test_connection_validates_input(client):
    r = client.post("/api/settings/test-connection", json={})
    assert r.status_code == 200
    assert r.json()["ok"] is False and "gerekli" in r.json()["mqtt"]["message"]


def test_status_events_and_ams(client):
    st = client.get("/api/status").json()
    assert st["mode"] == "simulation" and "ams" in st
    assert client.get("/api/ams").status_code == 200
    with client.stream("GET", "/api/events?once=true") as r:
        assert r.status_code == 200
        text = "".join(r.iter_text())
    assert '"type": "status"' in text
    assert client.post("/api/ams/0/0/assign", json={"spool_id": None}).status_code == 404


def test_sample_data_seed_and_clear(tmp_path):
    app = create_app(_config(tmp_path, seed_sample_data=True))
    with TestClient(app) as c:
        spools = c.get("/api/spools?status=all").json()
        names = sorted((s["color_name"], s["material"], s["remaining_g"]) for s in spools)
        assert ("Mavi", "PLA", 120.0) in names and ("Siyah", "PETG", 850.0) in names and len(spools) == 5
        assert c.get("/api/stats/summary").json()["critical_spools"] == 1  # Mavi PLA 120 g
        assert len(c.get("/api/jobs").json()) > 0
        own = c.post("/api/spools", json={"material": "ASA", "color_hex": "#FFFFFF"}).json()
        r = c.post("/api/sample-data/clear").json()
        assert r["deleted_spools"] == 5
        left = c.get("/api/spools?status=all").json()
        assert [s["id"] for s in left] == [own["id"]]
        assert c.get("/api/jobs").json() == []


def test_simulation_end_to_end(tmp_path):
    """Simülatör -> MQTT formatında rapor -> AMS eşleştirme -> durum makinesi -> düşüm."""
    app = create_app(_config(tmp_path, seed_sample_data=True, start_services=True))
    with TestClient(app) as c:
        mgr = app.state.ctx.manager
        sim = mgr.simulator
        assert sim is not None
        deadline = time.time() + 5
        while time.time() < deadline:
            slots = c.get("/api/ams").json()["units"]
            if slots and all(s["match_status"] == "matched" for s in slots[0]["slots"]):
                break
            time.sleep(0.1)
        assert all(s["match_status"] == "matched" for s in slots[0]["slots"])
        before = {s["id"]: s["remaining_g"] for s in c.get("/api/spools?status=all").json()}

        sim._prepare_seconds = 0.2
        info = sim.start_print(run_seconds=1.5)
        deadline = time.time() + 15
        job = None
        while time.time() < deadline:
            jobs = c.get("/api/jobs?status=finished").json()
            job = next((j for j in jobs if j["source"] == "simulation"), None)
            if job and job["filaments"]:
                break
            time.sleep(0.2)
        assert job is not None, "simülasyon baskısı tamamlanmadı"
        assert job["name"] == info["name"]
        assert job["needs_assignment"] is False
        assert job["thumbnail"]
        after = {s["id"]: s["remaining_g"] for s in c.get("/api/spools?status=all").json()}
        used = sum(f["used_g"] for f in job["filaments"])
        assert sum(before.values()) - sum(after.values()) == pytest.approx(used, abs=0.05)

        # Sahte FINISH sinyali yok sayılmış olmalı
        assert any(e["type"] == "status" for e in app.state.ctx.bus.history)

        r = c.post("/api/sim/ams-change", json={"slot": 1, "tray_type": "PLA", "color": "00AE42"})
        assert r.status_code == 200
        time.sleep(0.3)
        slot = c.get("/api/ams").json()["units"][0]["slots"][1]
        assert slot["match_status"] == "nomatch"
