"""Yazıcı IP keşfi: SSDP, ağ taraması, otomatik tetikleme ve canlı yeniden bağlanma."""
from __future__ import annotations

import asyncio
import socket
import threading
import time

import pytest

from app.services import discovery, printer_manager, settings_service
from app.services.discovery import DiscoveryResult
from app.services.mqtt_client import Backoff, BambuMqttClient

SN = "20P9TEST0000001"
OLD, NEW = "10.20.30.2", "10.20.30.3"


def notify(serial=SN):
    return (
        "NOTIFY * HTTP/1.1\r\nHost: 239.255.255.250:1990\r\nServer: UPnP/1.0\r\n"
        f"Location: {NEW}\r\nNT: urn:bambulab-com:device:3dprinter:1\r\nUSN: {serial}\r\n"
        "DevName.bambu.com: Fofana\r\n\r\n"
    ).encode()


def wait(check, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


# ------------------------------------------------------------------ SSDP


def test_parse_and_match_ssdp_packet():
    headers = discovery.parse_ssdp(notify())
    assert headers["usn"] == SN and headers["location"] == NEW
    assert discovery.ssdp_matches(notify(), SN.lower())
    assert discovery.ssdp_matches(notify(SN + "::urn:bambulab-com:device:3dprinter:1"), SN)
    assert not discovery.ssdp_matches(notify("BASKA"), SN)
    assert not discovery.ssdp_matches(notify(SN + "9"), SN)  # yalnızca önek eşleşmesi yetmez
    assert not discovery.ssdp_matches(b"\xff\x00 bozuk", SN)
    assert not discovery.ssdp_matches(notify(""), "")


def _listen_while_sending(packets, timeout=1.0):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    stop = threading.Event()

    def send():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as out:
            while not stop.is_set():
                for p in packets:
                    out.sendto(p, ("127.0.0.1", port))
                time.sleep(0.02)

    t = threading.Thread(target=send, daemon=True)
    t.start()
    try:
        return discovery.listen_ssdp(SN, timeout, ports=(port,))
    finally:
        stop.set()
        t.join()


def test_listen_returns_source_ip_of_matching_printer(monkeypatch):
    monkeypatch.setattr(discovery, "is_printer", lambda ip, serial: True)
    assert _listen_while_sending([notify("BASKA"), b"cop", notify()]) == "127.0.0.1"
    assert _listen_while_sending([notify("BASKA")], timeout=0.2) is None


def test_listen_rejects_spoofed_announcement(monkeypatch):
    monkeypatch.setattr(discovery, "is_printer", lambda ip, serial: False)
    assert _listen_while_sending([notify()], timeout=0.2) is None


def test_listening_port_can_be_shared_with_bambu_studio():
    first = discovery._ssdp_socket(0)
    port = first.getsockname()[1]
    second = discovery._ssdp_socket(port)
    assert second is not None
    first.close()
    second.close()


# ------------------------------------------------------------------ kimlik + tarama


def _cn(name: str, tag=0x13) -> bytes:
    return b"\x30\x10\x06\x03\x55\x04\x03" + bytes([tag, len(name)]) + name.encode()


def test_certificate_names_are_exact():
    der = b"\x30\x82" + _cn("BBL Device CA N6-V2") + _cn(SN, 0x0C)
    assert discovery.certificate_names(der) == {"BBL Device CA N6-V2", SN}
    assert SN not in discovery.certificate_names(_cn(SN + "9"))
    assert discovery.certificate_names(b"") == set()
    assert discovery.certificate_names(b"\x06\x03\x55\x04\x03\x13") == set()


def test_subnet_hosts_excludes_self():
    hosts = discovery.subnet_hosts("192.168.1.5")
    assert len(hosts) == 253 and hosts[0] == "192.168.1.1" and hosts[-1] == "192.168.1.254"
    assert "192.168.1.5" not in hosts


def test_scan_port_finds_only_open_hosts():
    async def run():
        server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        found = await discovery.scan_port(["127.0.0.1"], port, timeout=0.5)
        server.close()
        await server.wait_closed()
        return found, await discovery.scan_port(["127.0.0.1"], port, timeout=0.5)

    assert asyncio.run(run()) == (["127.0.0.1"], [])


def test_scan_never_sends_access_code_to_unknown_device(monkeypatch):
    async def fake_scan(hosts, *a, **kw):
        return ["192.168.1.9", NEW]

    logins = []
    monkeypatch.setattr(discovery, "local_ips", lambda hint="": ["192.168.1.5"])
    monkeypatch.setattr(discovery, "scan_port", fake_scan)
    monkeypatch.setattr(discovery, "is_printer", lambda host, serial: host == NEW)
    monkeypatch.setattr(discovery, "check_mqtt_connection",
                        lambda host, sn, code, timeout: logins.append((host, sn, code)) or {"ok": True, "message": ""})
    assert discovery.scan_network(SN, "kod", OLD) == NEW
    assert logins == [(NEW, SN, "kod")]


def test_discover_prefers_ssdp_then_falls_back_to_scan(monkeypatch):
    scans = []
    monkeypatch.setattr(discovery, "scan_network", lambda *a: scans.append(a) or NEW)
    monkeypatch.setattr(discovery, "listen_ssdp", lambda *a: OLD)
    assert (discovery.discover(SN, "k").ip, discovery.discover(SN, "k").method, scans) == (OLD, "ssdp", [])
    monkeypatch.setattr(discovery, "listen_ssdp", lambda *a: None)
    assert discovery.discover(SN, "k", OLD).method == "scan" and scans == [(SN, "k", OLD)]
    assert not discovery.discover(SN, "k", scan=False).ok and len(scans) == 1
    assert "Seri" in discovery.discover("").message


# ------------------------------------------------------------------ otomatik tetikleme + yeniden bağlanma


class FakePaho:
    """`online` adresine bağlanır, diğerlerinde zaman aşımına uğrar."""

    online = NEW
    attempts: list = []

    def __init__(self, owner):
        self.owner, self.up = owner, False

    def connect(self, host, port, keepalive):
        FakePaho.attempts.append(host)
        if host != FakePaho.online:
            raise TimeoutError()
        self.host = host
        self.owner._on_connect(self, None, None, 0)
        self.up = True

    def loop(self, timeout):
        time.sleep(0.005)
        if self.up and self.host == FakePaho.online:
            return 0
        if self.up:
            self.up = False
            self.owner._on_disconnect(self, None)
        return 7

    def disconnect(self):
        self.up = False

    def subscribe(self, *a, **kw):
        pass

    publish = subscribe


@pytest.fixture
def real(ctx, monkeypatch):
    FakePaho.online, FakePaho.attempts = NEW, []
    monkeypatch.setattr(BambuMqttClient, "_build", lambda self: FakePaho(self))
    monkeypatch.setattr(Backoff, "next_delay", lambda self: 0.02)
    monkeypatch.setattr(printer_manager.PrinterManager, "request_auto_sync", lambda self: None)
    with ctx.session() as s:
        for key, value in (("printer_ip", OLD), ("printer_serial", SN), ("access_code", "kod")):
            settings_service.set_value(s, key, value)
    yield ctx.manager
    ctx.manager.stop()


def toasts(ctx):
    return [e["data"]["message"] for e in ctx.bus.history if e["type"] == "toast"]


def test_unreachable_saved_ip_on_start_is_fixed_without_restart(ctx, real, monkeypatch):
    calls = []
    ctx.config.env_printer_ip = OLD
    ctx.config.env_path.write_text(f"# not\nBAMBU_PRINTER_IP={OLD}\nBAMBU_SERIAL={SN}\n", encoding="utf-8")
    monkeypatch.setattr(discovery, "discover",
                        lambda sn, code, hint, scan: calls.append((sn, code, hint)) or DiscoveryResult(NEW, "ssdp", ""))
    real.start()
    client = real.mqtt
    assert wait(lambda: real.connection == "connected")
    assert real.mqtt is client and client.host == NEW  # aynı istemci, yeni adres
    assert calls[0] == (SN, "kod", OLD)
    assert real.settings().printer_ip == NEW  # FTPS de her bağlantıda bunu okur
    assert ctx.config.env_path.read_text(encoding="utf-8") == f"# not\nBAMBU_PRINTER_IP={NEW}\nBAMBU_SERIAL={SN}\n"
    assert toasts(ctx) == [f"Yazıcının yeni IP adresi otomatik bulundu: {NEW}"]


def test_ip_change_while_running_is_followed(ctx, real, monkeypatch):
    FakePaho.online = OLD
    monkeypatch.setattr(discovery, "discover", lambda *a, **kw: DiscoveryResult(FakePaho.online, "ssdp", ""))
    real.start()
    assert wait(lambda: real.connection == "connected") and FakePaho.attempts == [OLD]
    FakePaho.online = NEW  # elektrik gidip geldi
    assert wait(lambda: real.mqtt.host == NEW and real.connection == "connected")
    assert FakePaho.attempts.count(OLD) >= 3  # ilk bağlantı + en az 2 başarısız deneme


def test_trigger_thresholds(ctx, real, monkeypatch):
    started = []
    monkeypatch.setattr(real, "_auto_discover", lambda: started.append(1))
    real.mode = "real"
    real._on_connect_failure(1, True)
    time.sleep(0.05)
    assert started == []
    real._on_connect_failure(2, True)
    real._on_connect_failure(1, False)
    assert wait(lambda: len(started) == 2)
    real.mode = "simulation"
    real._on_connect_failure(5, False)
    time.sleep(0.05)
    assert len(started) == 2


def test_network_is_not_scanned_on_every_retry_while_printer_is_off(ctx, real, monkeypatch):
    scans = []
    monkeypatch.setattr(discovery, "discover", lambda *a, scan, **kw: scans.append(scan) or DiscoveryResult())
    for _ in range(3):
        real._auto_discover()
    assert scans == [True, False, False]
    real._on_connection_status("connected", "")
    real._auto_discover()
    assert scans[-1] is True


def test_result_is_dropped_if_user_changed_settings_meanwhile(ctx, real):
    searched = real.settings()
    with ctx.session() as s:
        settings_service.set_value(s, "printer_ip", "10.0.0.7")
    assert real.apply_discovered_ip(NEW, searched) is False
    assert real.settings().printer_ip == "10.0.0.7" and toasts(ctx) == []


# ------------------------------------------------------------------ API


def test_discover_endpoint(client, monkeypatch):
    calls = []
    monkeypatch.setattr(discovery, "listen_ssdp", lambda *a: None)
    monkeypatch.setattr(discovery, "scan_network", lambda sn, code, hint: calls.append((sn, code)) or NEW)
    r = client.post("/api/settings/discover", json={}).json()
    assert r["ok"] is False and "Seri" in r["message"] and calls == []

    client.put("/api/settings", json={"printer_ip": OLD, "printer_serial": SN, "access_code": "kod"})
    r = client.post("/api/settings/discover").json()
    assert (r["ok"], r["ip"], r["previous_ip"], r["changed"], r["method"]) == (True, NEW, OLD, True, "scan")
    assert client.get("/api/settings").json()["printer_ip"] == NEW
    assert client.post("/api/settings/discover").json()["changed"] is False

    # Formdaki kaydedilmemiş seri numarası: ayarlara yazılmaz, kayıtlı kod başka cihaz için kullanılmaz
    client.put("/api/settings", json={"printer_ip": OLD})
    r = client.post("/api/settings/discover", json={"printer_serial": "BASKA"}).json()
    assert r["ok"] and not r["changed"] and calls[-1] == ("BASKA", "")
    assert client.get("/api/settings").json()["printer_ip"] == OLD
