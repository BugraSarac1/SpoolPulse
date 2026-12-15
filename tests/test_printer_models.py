"""Printer model detection, per-model capabilities and the model-aware UI data."""
from __future__ import annotations

from datetime import timedelta

import pytest

from app.models import AmsSlot
from app.services import bambu_cloud, printer_models as pm, settings_service
from app.services.bambu_cloud import HttpResponse
from app.services.jobs import tray_key
from app.timeutil import utcnow


def packed(current: int, target: int) -> int:
    """H2/X2 firmware packs temperatures: low 16 bits current, high 16 bits target."""
    return (target << 16) | current


# ------------------------------------------------------------------ name / module / serial lookup


@pytest.mark.parametrize(
    "name, key",
    [
        ("Bambu Lab X1 Carbon", "X1C"), ("X1C", "X1C"), ("Bambu Lab X1", "X1"), ("X1E", "X1E"),
        ("Bambu Lab P1P", "P1P"), ("P1S", "P1S"), ("Bambu Lab P2S", "P2S"),
        ("Bambu Lab A1", "A1"), ("Bambu Lab A1 mini", "A1MINI"), ("A1 Mini", "A1MINI"),
        ("Bambu Lab H2D", "H2D"), ("Bambu Lab H2D Pro", "H2DPRO"), ("H2C", "H2C"), ("H2S", "H2S"),
        ("Bambu Lab X2D", "X2D"), ("BL-P001", "X1C"), ("C11", "P1P"), ("C12", "P1S"), ("N1", "A1MINI"), ("N2S", "A1"),
    ],
)
def test_from_name_knows_every_model(name, key):
    m = pm.from_name(name)
    assert m is not None and m.known and m.key == key


def test_unknown_model_keeps_reported_name():
    m = pm.from_name("Bambu Lab Q9 Ultra")
    assert m is not None and not m.known
    assert m.name == "Q9 Ultra" and m.display_name == "Bambu Lab Q9 Ultra"
    assert pm.from_name("") is None


def test_display_name_and_picker():
    assert pm.MODELS["X2D"].display_name == "Bambu Lab X2D"
    keys = [o["key"] for o in pm.picker_options()]
    assert keys == pm.PICKER_ORDER and set(keys) <= set(pm.MODELS)
    for k in ("X1", "X1C", "X1E", "P1P", "P1S", "A1", "A1MINI", "H2D", "H2C", "H2S", "X2D"):
        assert k in keys


def test_get_version_product_name_wins():
    modules = [
        {"name": "ams/0", "product_name": "AMS", "sn": "AMS0001"},
        {"name": "ota", "product_name": "Bambu Lab H2D", "hw_ver": "OTA"},
    ]
    assert pm.from_modules(modules).key == "H2D"


@pytest.mark.parametrize(
    "hw, project, key",
    [("AP02", "", "X1E"), ("AP05", "", "X1C"), ("AP05", "N2S", "A1"), ("AP04", "C11", "P1P"), ("AP04", "C12", "P1S"), ("AP05", "N1", "A1MINI")],
)
def test_legacy_firmware_rules(hw, project, key):
    assert pm.from_modules([{"name": "mc"}, {"name": "ota", "hw_ver": hw, "project_name": project}]).key == key


def test_modules_without_hints_give_nothing():
    assert pm.from_modules([{"name": "mc", "hw_ver": "MC01"}]) is None
    assert pm.from_modules(None) is None


def test_serial_prefix_is_only_a_hint():
    assert pm.from_serial("01P00A000000000").key == "P1S"
    assert pm.from_serial("00M00A000000000").key == "X1C"
    assert pm.from_serial("ZZZ0000") is None and pm.from_serial("") is None


def test_detection_priority_manual_printer_cloud_serial():
    d = pm.detect(serial="01P00A000000000")
    assert (d.model.key, d.source) == ("P1S", pm.SOURCE_SERIAL)
    d = pm.detect(serial="01P00A000000000", cloud_product="Bambu Lab A1")
    assert (d.model.key, d.source) == ("A1", pm.SOURCE_CLOUD)
    d = pm.detect(serial="01P00A000000000", cloud_product="A1", reported="X2D")
    assert (d.model.key, d.source) == ("X2D", pm.SOURCE_PRINTER)
    d = pm.detect(serial="01P00A000000000", reported="X2D", manual="H2C")
    assert (d.model.key, d.source) == ("H2C", pm.SOURCE_MANUAL)
    # unknown model from the printer is shown with its own name
    d = pm.detect(reported="Bambu Lab Z5")
    assert d.model.display_name == "Bambu Lab Z5" and d.as_dict()["known"] is False
    assert pm.detect().as_dict()["key"] == ""


# ------------------------------------------------------------------ capabilities


def test_capabilities():
    for k in ("A1", "A1MINI", "P1P", "P1S"):
        assert not pm.MODELS[k].chamber_temp, k
    for k in ("X1C", "X1E", "H2D", "H2C", "H2S", "X2D"):
        assert pm.MODELS[k].chamber_temp, k
    assert {k for k, m in pm.MODELS.items() if m.dual_nozzle} == {"H2D", "H2DPRO", "H2C", "X2D"}
    # A1 serisi firmware 01.07'den beri AMS / AMS 2 Pro / AMS HT'yi de (hub ile 4 ünite) destekler
    assert pm.MODELS["A1MINI"].ams_types[0] == "AMS Lite" and "AMS 2 Pro" in pm.MODELS["A1"].ams_types
    assert pm.MODELS["P2S"].max_ams_units == 8
    assert "AMS HT" in pm.MODELS["X2D"].ams_types
    assert pm.MODELS["X1C"].ftps_dirs[0] == "/cache"
    assert pm.MODELS["A1"].ftps_dirs[0] == "/"


def test_ams_unit_types_and_names():
    modules = [
        {"name": "ams/0", "sn": "A0"}, {"name": "n3f/1", "sn": "A1"}, {"name": "n3s/128", "sn": "H0"},
        {"name": "ams_f1/0", "sn": ""}, {"name": "ams/2", "sn": "N/A"}, {"name": "ota", "sn": "X"},
    ]
    assert pm.ams_unit_types(modules) == {0: "AMS", 1: "AMS 2 Pro", 128: "AMS HT"}
    assert pm.ams_unit_types([{"name": "ams_f1/0", "sn": "L0"}]) == {0: "AMS Lite"}
    assert pm.ams_unit_name(0) == "AMS 1" and pm.ams_unit_name(1) == "AMS 2"
    assert pm.ams_unit_name(128) == "AMS HT 1" and pm.ams_unit_name(129) == "AMS HT 2"


def test_ams_ht_tray_keys_and_labels():
    assert tray_key(0) == (0, 0) and tray_key(7) == (1, 3)
    assert tray_key(16) == (128, 0) and tray_key(17) == (129, 0)
    assert tray_key(128) == (128, 0)
    assert AmsSlot(ams_id=0, tray_id=2).label == "A3"
    assert AmsSlot(ams_id=128, tray_id=0).label == "HT1"


# ------------------------------------------------------------------ live values


def test_single_nozzle_temperatures():
    state = {"nozzle_temper": 219.5, "nozzle_target_temper": 220, "bed_temper": 55, "bed_target_temper": 55, "nozzle_diameter": "0.4"}
    (n,) = pm.nozzles(state, pm.MODELS["P1S"])
    assert (n["label"], n["temp"], n["target"], n["active"], n["diameter"]) == ("main", 219.5, 220.0, True, "0.4")
    assert pm.bed_temps(state) == (55.0, 55.0)
    assert pm.chamber_temp(state) is None


def test_dual_nozzle_unpacking_and_active_extruder():
    state = {
        "device": {
            "extruder": {"state": 1 << 4, "info": [{"id": 0, "temp": packed(150, 0)}, {"id": 1, "temp": packed(218, 220)}]},
            "nozzle": {"info": [{"id": 0, "diameter": 0.4}, {"id": 1, "diameter": 0.6}]},
            "ctc": {"info": {"temp": packed(38, 0)}},
            "bed": {"info": {"temp": packed(60, 65)}},
        }
    }
    right, left = pm.nozzles(state, pm.MODELS["X2D"])
    assert (right["label"], right["temp"], right["active"]) == ("right", 150.0, False)
    assert (left["label"], left["temp"], left["target"], left["active"], left["diameter"]) == ("left", 218.0, 220.0, True, "0.6")
    assert pm.chamber_temp(state) == 38.0
    assert pm.bed_temps(state) == (60.0, 65.0)


def test_unknown_model_with_two_extruders_still_shows_both():
    state = {"device": {"extruder": {"state": 0, "info": [{"id": 0, "temp": packed(200, 210)}, {"id": 1, "temp": packed(30, 0)}]}}}
    assert [n["label"] for n in pm.nozzles(state, None)] == ["right", "left"]


def test_chamber_temper_field():
    assert pm.chamber_temp({"chamber_temper": 31}) == 31.0


# ------------------------------------------------------------------ manager / settings integration


def test_get_version_reply_stores_model_and_snapshot(ctx):
    m = ctx.manager
    m.mode = "real"
    m.refresh_model()
    m.ingest({"info": {"command": "get_version", "module": [
        {"name": "ota", "product_name": "Bambu Lab X2D"},
        {"name": "ams/0", "sn": "A0"}, {"name": "n3s/128", "sn": "H0"},
    ]}})
    with ctx.session() as s:
        assert settings_service.get_value(s, "printer_model_reported") == "X2D"
    assert m.model.model.key == "X2D" and m.model.source == pm.SOURCE_PRINTER
    assert m.ams_types == {0: "AMS", 128: "AMS HT"}

    with m._lock:
        m.state.update({"device": {"extruder": {"state": 0, "info": [
            {"id": 0, "temp": packed(215, 220)}, {"id": 1, "temp": packed(40, 0)}]}, "ctc": {"info": {"temp": packed(35, 0)}}}})
    snap = m.snapshot()
    assert snap["model"]["display_name"] == "Bambu Lab X2D"
    assert snap["has_chamber"] is True and snap["chamber"] == 35.0
    assert [n["label"] for n in snap["nozzles"]] == ["right", "left"] and snap["nozzles"][0]["active"]


def test_unknown_printer_model_is_stored_by_name(ctx):
    m = ctx.manager
    m.mode = "real"
    m.ingest({"info": {"command": "get_version", "module": [{"name": "ota", "product_name": "Bambu Lab Z9"}]}})
    assert m.model.model.display_name == "Bambu Lab Z9" and not m.model.model.known
    assert m.snapshot()["model"]["known"] is False


def test_models_without_chamber_hide_it(ctx):
    m = ctx.manager
    m.mode = "real"
    with ctx.session() as s:
        settings_service.set_value(s, "printer_model", "A1")
    m.refresh_model()
    with m._lock:
        m.state.update({"chamber_temper": 5, "nozzle_temper": 200, "nozzle_target_temper": 210})
    snap = m.snapshot()
    assert snap["has_chamber"] is False and snap.get("chamber") is None
    assert [(n["label"], n["temp"]) for n in snap["nozzles"]] == [("main", 200.0)]


def test_simulation_defaults_to_x1c(ctx):
    m = ctx.manager
    m.mode = "simulation"
    assert m.refresh_model().model.key == "X1C"


def test_settings_api_model_picker_and_onboarding(client):
    view = client.get("/api/settings").json()
    assert view["needs_onboarding"] is True
    assert {o["key"] for o in view["printer_model_options"]} >= {"X1C", "A1MINI", "H2D", "X2D"}
    assert view["time_zone"] is not None and "currency" in view

    view = client.put("/api/settings", json={"printer_model": "H2C", "currency": "EUR", "onboarding_done": True}).json()
    view = client.get("/api/settings").json()
    assert view["printer_model"] == "H2C" and view["currency"] == "EUR"
    assert view["printer_model_detected"]["key"] == "H2C" and view["printer_model_detected"]["source"] == "manual"
    assert view["needs_onboarding"] is False

    assert client.put("/api/settings", json={"currency": "EURO!"}).status_code == 422
    client.put("/api/settings", json={"printer_model": ""})
    assert client.get("/api/settings").json()["printer_model_detected"]["source"] != "manual"


def test_cloud_session_with_serial_enables_real_mode(ctx):
    with ctx.session() as s:
        settings_service.set_value(s, "simulation_mode", "false")
        settings_service.set_value(s, "printer_serial", "01P00A000000000")
        settings_service.save_cloud_session(s, "tok", "1234", "a@example.com", utcnow() + timedelta(days=30))
    eff = ctx.settings()
    assert not eff.has_lan_credentials and eff.has_credentials and not eff.simulation


# ------------------------------------------------------------------ Bambu Cloud device list

DEVICES = {"devices": [
    {"dev_id": "01P00A000000001", "name": "Workshop", "dev_product_name": "P1S", "dev_model_name": "C12",
     "online": True, "dev_access_code": "87654321"},
    {"dev_id": "0940000000000002", "name": "Office", "dev_product_name": "H2D", "online": False},
    {"name": "broken"},
]}


def test_fetch_devices_parses_and_hides_access_code(monkeypatch):
    monkeypatch.setattr(bambu_cloud, "http_request", lambda *a, **k: HttpResponse(200, DEVICES, ""))
    devices = bambu_cloud.fetch_devices("tok")
    assert [d.serial for d in devices] == ["01P00A000000001", "0940000000000002"]
    pub = devices[0].public()
    assert pub["product"] == "P1S" and pub["online"] is True
    assert "87654321" not in str(pub)


def test_fetch_devices_auth_error(monkeypatch):
    monkeypatch.setattr(bambu_cloud, "http_request", lambda *a, **k: HttpResponse(401, {}, ""))
    with pytest.raises(bambu_cloud.CloudAuthError):
        bambu_cloud.fetch_devices("tok")


def test_select_cloud_device_endpoint(client, monkeypatch):
    assert client.get("/api/cloud/devices").status_code == 400
    ctx = client.app.state.ctx
    with ctx.session() as s:
        settings_service.save_cloud_session(s, "tok", "1234", "a@example.com", utcnow() + timedelta(days=30))
    monkeypatch.setattr(bambu_cloud, "fetch_devices", lambda token: [
        bambu_cloud.CloudDevice(**{k: v for k, v in dict(serial=d["dev_id"], name=d.get("name", ""),
                                  product=d.get("dev_product_name", ""), model_id=d.get("dev_model_name", ""),
                                  online=bool(d.get("online")), access_code=d.get("dev_access_code", "")).items()})
        for d in DEVICES["devices"] if d.get("dev_id")])

    r = client.get("/api/cloud/devices")
    assert r.status_code == 200 and len(r.json()["devices"]) == 2 and "87654321" not in r.text
    assert client.post("/api/cloud/select-device", json={"serial": "NOPE"}).status_code == 404

    r = client.post("/api/cloud/select-device", json={"serial": "01P00A000000001"})
    assert r.status_code == 200 and "87654321" not in r.text
    view = r.json()["settings"]
    assert view["printer_serial"] == "01P00A000000001" and view["needs_onboarding"] is False
    assert view["printer_model_detected"]["key"] == "P1S" and view["printer_model_detected"]["source"] == "cloud"
    with ctx.session() as s:
        assert settings_service.get_value(s, "access_code") == "87654321"
