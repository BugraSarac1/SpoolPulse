"""Bambu Cloud: giriş / 2FA, hibrit MQTT (LAN -> bulut -> LAN) ve bulut geçmiş senkronizasyonu.

Tüm ağ çağrıları sahtedir (mock); gerçek Bambu sunucularına istek gitmez.
"""
from __future__ import annotations

import base64
import io
import json
import time
from datetime import timedelta

import pytest
from PIL import Image

from app.models import PrintJob, Setting, Spool
from app.services import ams as ams_service
from app.services import bambu_cloud, mqtt_client, print_history, printer_manager, settings_service
from app.services import jobs as job_service
from app.services.bambu_cloud import CloudError, HttpResponse
from app.services.mqtt_client import LINK_CLOUD, LINK_LAN, Backoff, BambuMqttClient, CloudCredentials
from app.timeutil import iso_utc, utcnow

SN = "01P00CLOUD00001"
UID = "1234567890"
EMAIL = "kullanici@example.com"
PASSWORD = "cok-gizli-sifre"


def jwt(username: str) -> str:
    def part(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{part({'alg': 'none'})}.{part({'username': username})}.imza"


TOKEN = jwt(f"u_{UID}")


def wait(check, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


class FakeHttp:
    """`bambu_cloud.http_request` yerine: (method, url-sonu) -> yanıt; çağrıları kaydeder."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, method, url, body=None, token="", headers=None, timeout=15.0):
        self.calls.append({"method": method, "url": url, "body": body, "token": token, "headers": headers or {}})
        for (m, suffix), resp in self.routes.items():
            if m == method and url.split("?")[0].endswith(suffix):
                return resp(body) if callable(resp) else resp
        raise AssertionError(f"beklenmeyen istek: {method} {url}")


def ok(data, cookies=None):
    return HttpResponse(200, data, json.dumps(data), cookies or {})


# ====================================================================== giriş


def test_login_direct_token_reads_uid_from_jwt(monkeypatch):
    http = FakeHttp({("POST", "/user/login"): ok({"accessToken": TOKEN, "loginType": "", "expiresIn": 7776000})})
    monkeypatch.setattr(bambu_cloud, "http_request", http)
    res = bambu_cloud.login(EMAIL, PASSWORD)
    assert res.status == "ok" and res.token == TOKEN and res.uid == UID
    assert timedelta(days=89) < res.expires_at - utcnow() <= timedelta(days=90)
    assert http.calls[0]["body"] == {"account": EMAIL, "password": PASSWORD}
    assert bambu_cloud.mqtt_username(res.uid) == f"u_{UID}"


def test_login_with_email_code(monkeypatch):
    http = FakeHttp({
        ("POST", "/user/login"): lambda body: ok({"accessToken": "opak-token", "expiresIn": 100})
        if body.get("code") == "123456" else ok({"accessToken": "", "loginType": "verifyCode"}),
        ("POST", "/sendemail/code"): ok({}),
        ("GET", "/my/preference"): ok({"uid": int(UID)}),
    })
    monkeypatch.setattr(bambu_cloud, "http_request", http)
    first = bambu_cloud.login(EMAIL, PASSWORD)
    assert first.status == "verify_code" and first.token == ""
    assert http.calls[1]["body"] == {"email": EMAIL, "type": "codeLogin"}  # kod e-postaya istendi
    res = bambu_cloud.login_with_code(EMAIL, "123456")
    # Token JWT değil: uid preference uç noktasından
    assert res.status == "ok" and res.token == "opak-token" and res.uid == UID
    assert http.calls[-1]["token"] == "opak-token"
    assert http.calls[2]["body"] == {"account": EMAIL, "code": "123456"}  # şifre ikinci adımda gönderilmez


def test_wrong_and_expired_email_code(monkeypatch):
    http = FakeHttp({
        ("POST", "/user/login"): lambda body: HttpResponse(400, {"code": 2 if body["code"] == "000000" else 1}, ""),
        ("POST", "/sendemail/code"): ok({}),
    })
    monkeypatch.setattr(bambu_cloud, "http_request", http)
    with pytest.raises(CloudError, match="hatalı"):
        bambu_cloud.login_with_code(EMAIL, "000000")
    with pytest.raises(CloudError, match="yeni bir kod"):
        bambu_cloud.login_with_code(EMAIL, "111111")
    assert http.calls[-1]["url"].endswith("/sendemail/code")


def test_login_with_authenticator_2fa(monkeypatch):
    http = FakeHttp({
        ("POST", "/user/login"): ok({"accessToken": "", "loginType": "tfa", "tfaKey": "tfa-anahtar"}),
        ("GET", "/api/csrf"): HttpResponse(204, {}, "", {"bbl_csrf_token": "csrf1"}),
        ("POST", "/api/sign-in/tfa"): ok({}, cookies={"token": TOKEN}),
    })
    monkeypatch.setattr(bambu_cloud, "http_request", http)
    first = bambu_cloud.login(EMAIL, PASSWORD)
    assert first.status == "tfa" and first.tfa_key == "tfa-anahtar"
    res = bambu_cloud.login_with_tfa(first.tfa_key, "654321")
    assert res.token == TOKEN and res.uid == UID
    tfa_call = http.calls[-1]
    assert tfa_call["body"] == {"tfaKey": "tfa-anahtar", "tfaCode": "654321"}
    assert tfa_call["headers"]["x-bbl-csrf-token"] == "csrf1"


def test_login_errors_are_readable(monkeypatch):
    monkeypatch.setattr(bambu_cloud, "http_request", FakeHttp({
        ("POST", "/user/login"): HttpResponse(400, {"message": "Incorrect password"}, ""),
    }))
    with pytest.raises(CloudError, match="Incorrect password"):
        bambu_cloud.login(EMAIL, "yanlis")
    monkeypatch.setattr(bambu_cloud, "http_request", FakeHttp({
        ("POST", "/user/login"): HttpResponse(403, {}, "<html>cloudflare</html>"),
    }))
    with pytest.raises(CloudError, match="Cloudflare"):
        bambu_cloud.login(EMAIL, PASSWORD)
    with pytest.raises(CloudError):
        bambu_cloud.login("", "")


# ====================================================================== API: yalnızca token + uid saklanır


@pytest.fixture
def fake_login(monkeypatch):
    state = {"kind": "ok"}

    def login(email, password):
        assert password == PASSWORD
        if state["kind"] == "ok":
            return bambu_cloud.LoginResult("ok", TOKEN, UID, utcnow() + timedelta(days=90), message="ok")
        return bambu_cloud.LoginResult(state["kind"], tfa_key="k" if state["kind"] == "tfa" else "", message="kod")

    def with_code(email, code):
        if code != "123456":
            raise CloudError("Doğrulama kodu hatalı.")
        return bambu_cloud.LoginResult("ok", TOKEN, UID, utcnow() + timedelta(days=90), message="ok")

    monkeypatch.setattr(bambu_cloud, "login", login)
    monkeypatch.setattr(bambu_cloud, "login_with_code", with_code)
    monkeypatch.setattr(bambu_cloud, "login_with_tfa", lambda key, code: with_code("", code))
    monkeypatch.setattr(bambu_cloud, "send_email_code", lambda email: None)
    return state


def _all_settings_text(client) -> str:
    ctx = client.app.state.ctx
    with ctx.session() as s:
        return json.dumps({r.key: r.value for r in s.query(Setting).all()})


def test_api_login_stores_only_token_and_uid(client, fake_login):
    r = client.post("/api/cloud/login", json={"email": EMAIL, "password": PASSWORD})
    assert r.status_code == 200 and r.json()["status"] == "ok"
    view = r.json()["settings"]
    assert view["cloud_logged_in"] and view["cloud_uid"] == UID and view["cloud_email"] == EMAIL
    stored = _all_settings_text(client)
    assert TOKEN in stored and UID in stored
    assert PASSWORD not in stored  # ham şifre asla kaydedilmez
    # Token arayüze ve JSON yedeğine sızmaz
    assert TOKEN not in client.get("/api/settings").text
    backup = client.get("/api/backup/json").json()
    assert {s["key"]: s["value"] for s in backup["settings"]}["cloud_token"] == "***"
    assert PASSWORD not in json.dumps(backup)


def test_api_email_code_flow_and_logout(client, fake_login):
    fake_login["kind"] = "verify_code"
    r = client.post("/api/cloud/login", json={"email": EMAIL, "password": PASSWORD})
    assert r.json()["status"] == "verify_code"
    assert not client.get("/api/settings").json()["cloud_logged_in"]
    assert client.post("/api/cloud/resend-code").status_code == 200
    bad = client.post("/api/cloud/verify", json={"code": "999999"})
    assert bad.status_code == 400 and "hatalı" in bad.json()["detail"]
    good = client.post("/api/cloud/verify", json={"code": "123456"})
    assert good.status_code == 200 and good.json()["settings"]["cloud_logged_in"]
    assert PASSWORD not in _all_settings_text(client)
    # Çıkış: token ve uid silinir
    out = client.post("/api/cloud/logout").json()
    assert out["settings"]["cloud_logged_in"] is False
    assert TOKEN not in _all_settings_text(client) and UID not in _all_settings_text(client)
    # Bekleyen giriş yokken doğrulama reddedilir
    assert client.post("/api/cloud/verify", json={"code": "123456"}).status_code == 400


def test_api_tfa_flow(client, fake_login):
    fake_login["kind"] = "tfa"
    assert client.post("/api/cloud/login", json={"email": EMAIL, "password": PASSWORD}).json()["status"] == "tfa"
    assert client.post("/api/cloud/resend-code").status_code == 400  # 2FA'da e-posta kodu yok
    assert client.post("/api/cloud/verify", json={"code": "123456"}).json()["status"] == "ok"


def test_expired_session_is_not_used(ctx):
    with ctx.session() as s:
        settings_service.set_value(s, "printer_serial", SN)
        settings_service.save_cloud_session(s, TOKEN, UID, EMAIL, utcnow() - timedelta(minutes=1))
        s.flush()
        eff = settings_service.effective(s, ctx.config)
        assert eff.cloud_expired and not eff.has_cloud
        assert settings_service.public_view(s, ctx.config)["cloud_expired"]
    assert ctx.manager.cloud_credentials() is None


# ====================================================================== hibrit MQTT


class FakePaho:
    """Hedef ana makineye göre bağlanan sahte paho istemcisi."""

    online: set = set()
    refused: set = set()  # CONNACK 5
    attempts: list = []

    def __init__(self, owner, cloud=None):
        self.owner, self.cloud, self.up, self.host = owner, cloud, False, None

    def connect(self, host, port, keepalive):
        FakePaho.attempts.append((host, self.cloud.username if self.cloud else "bblp"))
        if host in FakePaho.refused:
            self.host = host
            self.owner._on_connect(self, None, None, 5)
            return
        if host not in FakePaho.online:
            raise TimeoutError()
        self.host, self.up = host, True
        self.owner._on_connect(self, None, None, 0)

    def loop(self, timeout):
        time.sleep(0.005)
        if self.up and self.host in FakePaho.online:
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


LAN_IP = "192.168.1.50"
CLOUD_HOST = "us.mqtt.bambulab.com"


@pytest.fixture
def hybrid(monkeypatch):
    FakePaho.online, FakePaho.refused, FakePaho.attempts = set(), set(), []
    reachable = {"lan": False}
    monkeypatch.setattr(mqtt_client, "probe_lan", lambda host, port=8883, timeout=3.0: reachable["lan"])
    monkeypatch.setattr(BambuMqttClient, "_build", lambda self, cloud=None: FakePaho(self, cloud))
    monkeypatch.setattr(Backoff, "next_delay", lambda self: 0.02)
    statuses = []
    creds = {"value": CloudCredentials(f"u_{UID}", TOKEN, CLOUD_HOST)}
    client = BambuMqttClient(
        LAN_IP, SN, "kod", on_report=lambda r: None,
        on_status=lambda st, d: statuses.append((st, d)),
        cloud=lambda: creds["value"], lan_recheck_s=0.1,
    )
    yield client, reachable, statuses, creds
    client.stop()


def test_lan_reachable_connects_locally(hybrid):
    client, reachable, statuses, _ = hybrid
    reachable["lan"] = True
    FakePaho.online = {LAN_IP, CLOUD_HOST}
    client.start()
    assert wait(lambda: client.connected)
    assert client.link == LINK_LAN and FakePaho.attempts == [(LAN_IP, "bblp")]
    assert ("connected", "Yazıcıya yerel ağdan bağlanıldı") in statuses


def test_unreachable_lan_falls_back_to_cloud_then_silently_returns(hybrid):
    client, reachable, statuses, _ = hybrid
    FakePaho.online = {LAN_IP, CLOUD_HOST}
    client.start()
    assert wait(lambda: client.connected and client.link == LINK_CLOUD)
    # Bulut kimliği: u_<uid> / accessToken
    assert FakePaho.attempts == [(CLOUD_HOST, f"u_{UID}")]
    assert statuses[-1][0] == "connected" and "Bambu Cloud" in statuses[-1][1]
    mark = len(statuses)
    reachable["lan"] = True  # eve dönüldü
    assert wait(lambda: client.connected and client.link == LINK_LAN)
    assert FakePaho.attempts[-1] == (LAN_IP, "bblp")
    # Sessiz geçiş: arada "bağlantı koptu / bağlanıyor / hata" bildirimi yok
    assert [st for st, _ in statuses[mark:]] == ["connected"]


def test_lan_port_open_but_session_refused_uses_cloud(hybrid):
    client, reachable, statuses, _ = hybrid
    reachable["lan"] = True
    FakePaho.online, FakePaho.refused = {CLOUD_HOST}, {LAN_IP}
    client.start()
    assert wait(lambda: client.connected and client.link == LINK_CLOUD)
    assert FakePaho.attempts[:2] == [(LAN_IP, "bblp"), (CLOUD_HOST, f"u_{UID}")]


def test_without_cloud_session_behaviour_is_lan_only(hybrid):
    client, reachable, statuses, creds = hybrid
    creds["value"] = None
    FakePaho.online = {CLOUD_HOST}
    failures = []
    client.on_failure = lambda n, ever: failures.append(n)
    client.start()
    assert wait(lambda: len(failures) >= 2)
    assert {a for a in FakePaho.attempts} == {(LAN_IP, "bblp")}  # buluta hiç gidilmedi
    assert not client.connected


def test_cloud_blocked_reports_clear_error(hybrid):
    client, reachable, statuses, _ = hybrid
    FakePaho.online = set()  # okul ağı 8883'ü engelliyor
    failures = []
    client.on_failure = lambda n, ever: failures.append(n)
    client.start()
    assert wait(lambda: failures)
    assert any(st == "error" and "8883" in d for st, d in statuses)


def test_cloud_rejected_token_message(hybrid):
    client, reachable, statuses, _ = hybrid
    FakePaho.refused = {CLOUD_HOST}
    client.start()
    assert wait(lambda: any(st == "error" and "yeniden giriş" in d for st, d in statuses))


def test_logout_while_on_cloud_returns_to_lan_attempts(hybrid):
    client, reachable, statuses, creds = hybrid
    FakePaho.online = {CLOUD_HOST}
    client.start()
    assert wait(lambda: client.connected and client.link == LINK_CLOUD)
    creds["value"] = None
    client.reconnect()
    assert wait(lambda: FakePaho.attempts[-1] == (LAN_IP, "bblp"))
    assert wait(lambda: not client.connected)


def test_status_badge_shows_link(ctx, monkeypatch):
    m = ctx.manager
    m.mode = "real"

    class C:
        connected, link = True, LINK_CLOUD

    m.mqtt = C()
    assert m.snapshot()["link"] == "cloud"
    C.link = LINK_LAN
    assert m.snapshot()["link"] == "lan"
    C.connected = False
    assert m.snapshot()["link"] == ""
    m.mqtt = None


# ====================================================================== bulut geçmiş senkronizasyonu

TRAYS = [(0, 0, "PLA", "#161616"), (0, 1, "PLA", "#FFFFFF"), (0, 2, "PETG", "#FF0000")]


def png_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (0, 200, 0)).save(buf, format="PNG")
    return buf.getvalue()


def hit(task_id, title, start, minutes=60, status=2, mapping=((0, "161616", "PLA", 20.0),), **extra):
    end = start + timedelta(minutes=minutes)
    return {
        "id": int(task_id), "title": title, "status": status, "deviceId": SN,
        "cover": f"https://bulut.example/{task_id}.png",
        "startTime": iso_utc(start), "endTime": iso_utc(end),
        "weight": sum(m[3] for m in mapping), "costTime": minutes * 60, "plateIndex": 1,
        "amsDetailMapping": [
            {"ams": ams, "sourceColor": color + "FF", "filamentType": typ, "weight": g} for ams, color, typ, g in mapping
        ],
        **extra,
    }


@pytest.fixture
def cloud(ctx, make_spool, monkeypatch):
    spools = {
        "black": make_spool("PLA", "#161616", remaining=1000.0, color_name="Siyah"),
        "white": make_spool("PLA", "#FFFFFF", remaining=1000.0, color_name="Beyaz"),
        "red": make_spool("PETG", "#FF0000", remaining=1000.0, color_name="Kırmızı"),
    }
    with ctx.session() as s:
        ams_service.sync_trays(s, TRAYS, tolerance=20)
        for key, value in (("printer_ip", LAN_IP), ("printer_serial", SN), ("access_code", "kod")):
            settings_service.set_value(s, key, value)
        settings_service.save_cloud_session(s, TOKEN, UID, EMAIL, utcnow() + timedelta(days=30))
        # Takip 3 gün önce başladı: daha eski bulut görevleri içe aktarılmaz
        settings_service.set_value(s, print_history.AUTO_SINCE_KEY, iso_utc(utcnow() - timedelta(days=3)))
    hits = []
    calls = {"tasks": 0, "covers": []}

    def fetch(token, serial="", limit=20):
        assert token == TOKEN and serial == SN
        calls["tasks"] += 1
        return [bambu_cloud.parse_task(h) for h in hits]

    monkeypatch.setattr(bambu_cloud, "fetch_tasks", fetch)
    monkeypatch.setattr(bambu_cloud, "download_cover", lambda url: calls["covers"].append(url) or png_bytes())
    ctx.manager.mode = "real"
    return ctx.manager, hits, spools, calls


def _remaining(ctx, spool_id):
    with ctx.session() as s:
        return s.get(Spool, spool_id).remaining_g


def _jobs(ctx):
    with ctx.session() as s:
        return s.query(PrintJob).order_by(PrintJob.id).all()


def test_finished_cloud_task_is_imported_with_cover_grams_and_ams(ctx, cloud):
    m, hits, spools, calls = cloud
    start = utcnow() - timedelta(hours=5)
    hits.append(hit(101, "Okul Projesi", start, minutes=90,
                    mapping=((0, "161616", "PLA", 30.0), (1, "FFFFFF", "PLA", 12.5))))
    res = m.sync_from_cloud()
    assert len(res["imported"]) == 1 and not res.get("error")
    (job,) = _jobs(ctx)
    assert job.source == "cloud" and job.cloud_task_id == "101" and job.status == "finished"
    assert job.thumbnail and (ctx.config.thumbnails_dir / job.thumbnail).exists()
    assert job.started_at == start and job.duration_s == 90 * 60
    assert [(f.ams_slot, f.match_source, f.used_g) for f in job.filaments] == [
        ("A1", "ams_mapping", 30.0), ("A2", "ams_mapping", 12.5)]
    assert _remaining(ctx, spools["black"]) == 970.0 and _remaining(ctx, spools["white"]) == 987.5
    # Tekrar senkronizasyon: mükerrer kayıt yok, ikinci kez düşülmez
    again = m.sync_from_cloud()
    assert again["imported"] == [] and again["skipped"] == 1
    assert len(_jobs(ctx)) == 1 and _remaining(ctx, spools["black"]) == 970.0


def test_failed_cloud_task_deducts_proportionally(ctx, cloud):
    m, hits, spools, _ = cloud
    # 120 dk planlı, 30 dk sonra iptal -> %25
    h = hit(102, "İptal", utcnow() - timedelta(hours=3), minutes=30, status=3,
            mapping=((2, "FF0000", "PETG", 40.0),))
    h["costTime"] = 120 * 60
    hits.append(h)
    m.sync_from_cloud()
    (job,) = _jobs(ctx)
    assert job.status == "failed" and job.progress == 25.0
    assert _remaining(ctx, spools["red"]) == 990.0


def test_running_old_deleted_and_other_tasks_are_skipped(ctx, cloud):
    m, hits, spools, _ = cloud
    hits.append(hit(201, "Sürüyor", utcnow() - timedelta(minutes=20), status=4))  # henüz bitmedi
    hits.append(hit(202, "Çok eski", utcnow() - timedelta(days=30)))  # takip başlamadan önce
    hits.append(hit(203, "Silinecek", utcnow() - timedelta(hours=10)))
    m.sync_from_cloud()
    (job,) = _jobs(ctx)
    assert job.cloud_task_id == "203"
    with ctx.session() as s:
        job_service.delete_job(s, s.get(PrintJob, job.id), refund=True)
    assert m.sync_from_cloud()["imported"] == []  # silinen baskı geri gelmez
    assert _jobs(ctx) == [] and _remaining(ctx, spools["black"]) == 1000.0


def test_print_tracked_on_lan_is_not_duplicated(ctx, cloud):
    """Evde MQTT/FTPS ile kaydedilmiş baskı, okulda bulut listesinde görülünce tekrar eklenmez."""
    m, hits, spools, _ = cloud
    start = utcnow() - timedelta(hours=8)
    with ctx.session() as s:
        job = job_service.create_running_job(s, "Ev Baskısı", source="printer", started_at=start + timedelta(minutes=6))
        job.printer_task = "Ev Baskısı_plate_1"
        job_service.finalize_job(s, job, "finished", 100, settings_service.effective(s, ctx.config),
                                 finished_at=start + timedelta(minutes=58))
        job.thumbnail = "var.png"
        job.filaments.append(job_service.JobFilament(filament_index=1, planned_g=5.0, used_g=5.0))
    hits.append(hit(301, "Bulutta başka ad", start, minutes=60))
    res = m.sync_from_cloud()
    assert res["imported"] == [] and len(_jobs(ctx)) == 1
    assert _jobs(ctx)[0].cloud_task_id == "301"  # bir dahaki sefere doğrudan kimlikle eşleşir


def test_record_missing_data_is_completed_from_cloud(ctx, cloud):
    """Bulut MQTT'si ile açılan ama FTPS'ten verisi alınamayan baskı: görsel + gramaj buluttan."""
    m, hits, spools, _ = cloud
    start = utcnow() - timedelta(hours=4)
    with ctx.session() as s:
        job = job_service.create_running_job(s, "Eksik", source="printer", started_at=start + timedelta(minutes=3))
        job_service.finalize_job(s, job, "finished", 100, settings_service.effective(s, ctx.config),
                                 finished_at=start + timedelta(minutes=60))
    hits.append(hit(401, "Eksik", start, minutes=60, mapping=((1, "FFFFFF", "PLA", 18.0),)))
    res = m.sync_from_cloud()
    assert len(res["updated"]) == 1 and res["imported"] == []
    (job,) = _jobs(ctx)
    assert job.thumbnail and job.cloud_task_id == "401"
    assert job.total_used_g == 18.0 and _remaining(ctx, spools["white"]) == 982.0


def test_running_record_is_closed_from_cloud_when_mqtt_is_blocked(ctx, cloud):
    """Evde başlayan baskı okuldayken biter; okul 8883'ü engelliyor -> HTTPS ile kapatılır ve düşülür."""
    m, hits, spools, _ = cloud
    start = utcnow() - timedelta(hours=2)
    with ctx.session() as s:
        job = job_service.create_running_job(s, "Uzun Baskı", source="printer", started_at=start)
        job.printer_task = "Uzun Baskı"
        job_id = job.id
    m.tracker.reset()
    m.tracker._restore()
    assert m.tracker.active_job_id == job_id
    hits.append(hit(501, "Uzun Baskı", start - timedelta(minutes=1), minutes=100,
                    mapping=((0, "161616", "PLA", 44.0),)))
    res = m.sync_from_cloud()
    assert res["closed"] == [job_id]
    (job,) = _jobs(ctx)
    assert job.status == "finished" and job.closed_by == "cloud" and job.total_used_g == 44.0
    assert m.tracker.active_job_id is None
    assert _remaining(ctx, spools["black"]) == 956.0


def test_running_record_left_alone_while_live_reports_arrive(ctx, cloud):
    m, hits, spools, _ = cloud
    start = utcnow() - timedelta(hours=2)
    with ctx.session() as s:
        job = job_service.create_running_job(s, "Canlı", source="printer", started_at=start)

    class Live:
        connected, link = True, LINK_CLOUD

    m.mqtt = Live()
    hits.append(hit(601, "Canlı", start, minutes=100))
    assert m.sync_from_cloud()["closed"] == []
    assert _jobs(ctx)[0].status == "running"  # bitişi canlı rapordan takipçi kaydedecek
    m.mqtt = None


def test_ftps_does_not_duplicate_cloud_import(ctx, cloud):
    from app.services.ftps_client import RemoteFile

    m, hits, spools, _ = cloud
    start = utcnow() - timedelta(hours=6)
    hits.append(hit(701, "Bulut adı", start, minutes=60))
    m.sync_from_cloud()
    with ctx.session() as s:
        records = print_history.recorded_prints(s)
    f = RemoteFile(path="/cache/Bambaşka dosya adı.gcode.3mf", modified=start + timedelta(seconds=30), size=1)
    assert print_history.is_file_recorded(records, f)


def test_cloud_sync_errors_and_preconditions(ctx, cloud, monkeypatch):
    m, hits, spools, _ = cloud

    def boom(*a, **kw):
        raise bambu_cloud.CloudAuthError("Bambu Cloud oturumunun süresi dolmuş; yeniden giriş yapın.")

    monkeypatch.setattr(bambu_cloud, "fetch_tasks", boom)
    res = m.sync_from_cloud()
    assert res["error"] and "yeniden giriş" in res["message"]
    m.mode = "simulation"
    assert m.sync_from_cloud()["error"]
    m.mode = "real"
    with ctx.session() as s:
        settings_service.clear_cloud_session(s)
    assert "giriş yapılmamış" in m.sync_from_cloud()["message"]


def test_cloud_sync_endpoint(client, monkeypatch):
    ctx = client.app.state.ctx
    ctx.manager.mode = "real"
    monkeypatch.setattr(ctx.manager, "sync_from_cloud", lambda: {"imported": [], "skipped": 0, "message": "tamam"})
    assert client.post("/api/sync/cloud").json()["message"] == "tamam"


# ====================================================================== süren baskı: bulut verisi


def test_active_print_on_cloud_gets_cover_grams_and_mapping(ctx, cloud, monkeypatch):
    m, hits, spools, calls = cloud

    class Live:
        connected, link = True, LINK_CLOUD

    m.mqtt = Live()
    monkeypatch.setattr(printer_manager.threading, "Thread", _InlineThread)
    monkeypatch.setattr(m, "_studio_project", lambda *a: None)
    monkeypatch.setattr(m, "_download_active_project", lambda *a: pytest.fail("buluttayken FTPS denenmemeli"))
    hits.append(hit(801, "Canlı Bulut", utcnow() - timedelta(minutes=2), minutes=50, status=4,
                    mapping=((1, "FFFFFF", "PLA", 22.0),)))
    hits[0]["endTime"] = None
    events = m.ingest({"print": {"gcode_state": "RUNNING", "subtask_name": "Canlı Bulut", "mc_percent": 3,
                                 "layer_num": 1, "task_id": "801", "subtask_id": "9001"}})
    assert "job_started" in events
    (job,) = _jobs(ctx)
    assert job.cloud_task_id == "801" and job.thumbnail
    assert [(f.planned_g, f.ams_slot, f.match_source) for f in job.filaments] == [(22.0, "A2", "ams_mapping")]
    # Bitince bulut eşlemesindeki makaradan düşülür
    m.ingest({"print": {"gcode_state": "FINISH", "subtask_name": "Canlı Bulut", "mc_percent": 100,
                        "task_id": "801", "subtask_id": "9001"}})
    assert _remaining(ctx, spools["white"]) == 978.0
    # Sonraki bulut senkronizasyonu aynı baskıyı tekrar eklemez
    hits[0]["status"], hits[0]["endTime"] = 2, iso_utc(utcnow())
    assert m.sync_from_cloud()["imported"] == []
    assert len(_jobs(ctx)) == 1
    m.mqtt = None


class _InlineThread:
    def __init__(self, target, args=(), kwargs=None, **kw):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


def test_parse_task_and_overlap_helpers():
    t = bambu_cloud.parse_task({
        "id": 9, "title": "X", "status": 2, "startTime": "2026-12-01T10:00:00.123Z", "endTime": "2026-12-01T11:00:00Z",
        "amsDetailMapping": [{"amsId": 255, "slotId": 0, "sourceColor": "00FF00FF", "filamentType": "PETG", "weight": 3}],
    })
    assert t.duration_s == 3600 and t.filaments[0].color == "#00FF00"
    assert [job_service.tray_key(v) for v in bambu_cloud.task_tray_mapping(t)] == [(255, 0)]
    p = bambu_cloud.task_to_project(t)
    assert p.total_g == 3.0 and p.sent_at == t.start
    s0 = t.start
    assert bambu_cloud.tasks_overlap((s0, t.end), (s0 + timedelta(minutes=30), s0 + timedelta(hours=2)))
    assert not bambu_cloud.tasks_overlap((s0, t.end), (t.end + timedelta(minutes=5), t.end + timedelta(hours=1)))
    assert bambu_cloud.tasks_overlap((s0, None), (s0 + timedelta(minutes=1), None))
