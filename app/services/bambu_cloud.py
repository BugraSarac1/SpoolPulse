"""Bambu Cloud HTTPS istemcisi: giriş, kullanıcı kimliği ve baskı görevleri (my/tasks).

Resmî olmayan, topluluk tarafından belgelenmiş API (OpenBambuAPI, ha-bambulab):

* Giriş: ``POST /v1/user-service/user/login`` ``{"account", "password"}``
    - ``loginType == ""``         -> ``accessToken`` döner (~90 gün geçerli)
    - ``loginType == "verifyCode"`` -> e-postaya kod gönderilir (``sendemail/code``), sonra
      ``{"account", "code"}`` ile yeniden giriş yapılır
    - ``loginType == "tfa"``      -> doğrulayıcı uygulama kodu: ``bambulab.com/api/sign-in/tfa``
      (``tfaKey`` + ``tfaCode``), token ``token`` çerezinde döner
* MQTT kullanıcı adı ``u_<uid>``: JWT ise içindeki ``username``, değilse ``my/preference`` -> ``uid``
* Görevler: ``GET /v1/user-service/my/tasks?deviceId=<SN>&limit=N`` -> ``hits``
  ``status``: 2 = bitti, 3 = iptal / başarısız; diğer değerler (1, 4 …) belgelenmemiş -> sürüyor sayılır.

Ham şifre hiçbir yerde saklanmaz; yalnızca istek gövdesinde bir kez gönderilir.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from app.services.threemf_parser import ParsedFilament, ParsedProject, normalize_hex
from app.timeutil import UTC_MIN, parse_iso, utcnow

log = logging.getLogger(__name__)

API_BASE = "https://api.bambulab.com"
WEB_BASE = "https://bambulab.com"
MQTT_HOST = "us.mqtt.bambulab.com"
MQTT_PORT = 8883
HTTP_TIMEOUT = 15.0
DEFAULT_TOKEN_LIFETIME_S = 7776000  # ~90 gün (giriş yanıtındaki expiresIn)

TASK_FINISHED = 2
TASK_FAILED = 3

HEADERS = {
    "User-Agent": "spoolpulse/1.1",
    "Accept": "application/json",
    "Content-Type": "application/json",
    "X-BBL-Client-Name": "spoolpulse",
    "X-BBL-Client-Type": "homeautomation",
    "X-BBL-Client-Version": "01.00.00.00",
    "X-BBL-Language": "tr-TR",
}


class CloudError(Exception):
    """Kullanıcıya gösterilebilir (Türkçe) Bambu Cloud hatası."""

    def __init__(self, message: str, status: int = 0, code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class CloudAuthError(CloudError):
    """Token geçersiz / süresi dolmuş: yeniden giriş gerekir."""


def ssl_context() -> ssl.SSLContext:
    """Sertifika DOĞRULAMALI bağlam (yazıcının self-signed LAN bağlantısının aksine)."""
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:  # pragma: no cover
        return ssl.create_default_context()


# ------------------------------------------------------------------ HTTP


@dataclass
class HttpResponse:
    status: int
    data: object
    text: str
    cookies: Dict[str, str] = field(default_factory=dict)


def _cookies(headers) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for raw in headers.get_all("Set-Cookie") or []:
        name, sep, rest = raw.partition("=")
        if sep:
            out[name.strip()] = rest.split(";", 1)[0].strip()
    return out


def http_request(
    method: str,
    url: str,
    body: Optional[dict] = None,
    token: str = "",
    headers: Optional[Dict[str, str]] = None,
    timeout: float = HTTP_TIMEOUT,
) -> HttpResponse:
    """JSON isteği. HTTP hata kodları istisna değil, `HttpResponse.status` olarak döner."""
    hdrs = dict(HEADERS)
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    hdrs.update(headers or {})
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as resp:
            status, raw, cookies = resp.status, resp.read(), _cookies(resp.headers)
    except urllib.error.HTTPError as exc:
        status, raw, cookies = exc.code, exc.read() or b"", _cookies(exc.headers)
    except (socket.timeout, TimeoutError):
        raise CloudError("Bambu Cloud yanıt vermedi (zaman aşımı). İnternet bağlantınızı kontrol edin.")
    except urllib.error.URLError as exc:
        raise CloudError(f"Bambu Cloud'a ulaşılamadı: {getattr(exc, 'reason', exc)}")
    except OSError as exc:
        raise CloudError(f"Bambu Cloud ağ hatası: {exc}")
    text = raw.decode("utf-8", errors="replace")
    try:
        parsed: object = json.loads(text) if text.strip() else {}
    except ValueError:
        parsed = {}
    return HttpResponse(status, parsed, text, cookies)


def _check_blocked(resp: HttpResponse) -> None:
    if resp.status in (403, 429) and "cloudflare" in resp.text.lower():
        raise CloudError("Bambu Cloud isteği güvenlik duvarına (Cloudflare) takıldı. Birkaç dakika sonra tekrar deneyin.",
                         resp.status)


def _error_text(resp: HttpResponse) -> str:
    data = resp.data if isinstance(resp.data, dict) else {}
    return str(data.get("message") or data.get("error") or resp.text[:200] or f"HTTP {resp.status}")


# ------------------------------------------------------------------ giriş


@dataclass
class LoginResult:
    status: str  # ok | verify_code | tfa
    token: str = ""
    uid: str = ""
    expires_at: Optional[datetime] = None
    tfa_key: str = ""
    message: str = ""


def _token_result(token: str, expires_in, uid: str = "") -> LoginResult:
    try:
        seconds = int(expires_in or 0) or DEFAULT_TOKEN_LIFETIME_S
    except (TypeError, ValueError):
        seconds = DEFAULT_TOKEN_LIFETIME_S
    uid = uid or fetch_uid(token)
    return LoginResult("ok", token=token, uid=uid, expires_at=utcnow() + timedelta(seconds=seconds),
                       message="Bambu Cloud'a giriş yapıldı.")


def login(email: str, password: str) -> LoginResult:
    email, password = (email or "").strip(), password or ""
    if not email or not password:
        raise CloudError("E-posta ve şifre gerekli.")
    resp = http_request("POST", f"{API_BASE}/v1/user-service/user/login", {"account": email, "password": password})
    _check_blocked(resp)
    data = resp.data if isinstance(resp.data, dict) else {}
    if resp.status != 200:
        raise CloudError(f"Giriş başarısız: {_error_text(resp)}", resp.status)
    login_type = str(data.get("loginType") or "")
    if data.get("accessToken"):
        return _token_result(str(data["accessToken"]), data.get("expiresIn"))
    if login_type == "verifyCode":
        send_email_code(email)
        return LoginResult("verify_code", message="Bambu Lab e-posta adresinize 6 haneli bir doğrulama kodu gönderdi.")
    if login_type == "tfa":
        return LoginResult("tfa", tfa_key=str(data.get("tfaKey") or ""),
                           message="İki adımlı doğrulama açık: doğrulayıcı uygulamadaki 6 haneli kodu girin.")
    raise CloudError(f"Giriş başarısız: {_error_text(resp)}", resp.status)


def send_email_code(email: str) -> None:
    resp = http_request("POST", f"{API_BASE}/v1/user-service/user/sendemail/code",
                        {"email": (email or "").strip(), "type": "codeLogin"})
    _check_blocked(resp)
    if resp.status != 200:
        raise CloudError(f"Doğrulama kodu gönderilemedi: {_error_text(resp)}", resp.status)


def login_with_code(email: str, code: str) -> LoginResult:
    """E-postaya gelen kodla giriş."""
    code = (code or "").strip()
    if not code:
        raise CloudError("Doğrulama kodu gerekli.")
    resp = http_request("POST", f"{API_BASE}/v1/user-service/user/login",
                        {"account": (email or "").strip(), "code": code})
    _check_blocked(resp)
    data = resp.data if isinstance(resp.data, dict) else {}
    if resp.status == 200 and data.get("accessToken"):
        return _token_result(str(data["accessToken"]), data.get("expiresIn"))
    if data.get("code") == 1:
        send_email_code(email)
        raise CloudError("Kodun süresi dolmuş; e-postanıza yeni bir kod gönderildi.", resp.status, 1)
    if data.get("code") == 2:
        raise CloudError("Doğrulama kodu hatalı.", resp.status, 2)
    raise CloudError(f"Kod doğrulanamadı: {_error_text(resp)}", resp.status)


def login_with_tfa(tfa_key: str, code: str) -> LoginResult:
    """Doğrulayıcı uygulama (2FA) koduyla giriş: önce CSRF çerezi, sonra sign-in/tfa."""
    code = (code or "").strip()
    if not tfa_key or not code:
        raise CloudError("2FA kodu gerekli; girişi baştan başlatın.")
    csrf = http_request("GET", f"{WEB_BASE}/api/csrf")
    _check_blocked(csrf)
    token = csrf.cookies.get("bbl_csrf_token", "")
    if not token:
        raise CloudError("2FA doğrulaması başlatılamadı (CSRF çerezi alınamadı).", csrf.status)
    resp = http_request(
        "POST", f"{WEB_BASE}/api/sign-in/tfa", {"tfaKey": tfa_key, "tfaCode": code},
        headers={"x-bbl-csrf-token": token, "Cookie": f"bbl_csrf_token={token}"},
    )
    _check_blocked(resp)
    access = resp.cookies.get("token", "")
    if resp.status == 200 and access:
        return _token_result(access, None)
    if "incorrect" in resp.text.lower():
        raise CloudError("2FA kodu hatalı.", resp.status, 2)
    raise CloudError(f"2FA doğrulanamadı: {_error_text(resp)}", resp.status)


def _jwt_username(token: str) -> str:
    parts = token.split(".")
    if len(parts) != 3:
        return ""
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
    except (ValueError, UnicodeDecodeError):
        return ""
    name = str(claims.get("username") or "") if isinstance(claims, dict) else ""
    return name[2:] if name.startswith("u_") else ""


def fetch_uid(token: str) -> str:
    """Kullanıcının sayısal kimliği (MQTT kullanıcı adı `u_<uid>`)."""
    uid = _jwt_username(token)
    if uid:
        return uid
    resp = http_request("GET", f"{API_BASE}/v1/design-user-service/my/preference", token=token)
    _check_blocked(resp)
    if resp.status in (401, 403):
        raise CloudAuthError("Bambu Cloud oturumu geçersiz.", resp.status)
    data = resp.data if isinstance(resp.data, dict) else {}
    uid = str(data.get("uid") or "").strip()
    if resp.status != 200 or not uid:
        raise CloudError(f"Kullanıcı kimliği alınamadı: {_error_text(resp)}", resp.status)
    return uid


@dataclass
class CloudDevice:
    serial: str
    name: str = ""
    product: str = ""  # dev_product_name: "X1 Carbon", "P1S", "H2D" …
    model_id: str = ""  # dev_model_name: "BL-P001", "C12" …
    online: bool = False
    access_code: str = ""  # LAN Access Code (gizli: arayüze gönderilmez)

    def public(self) -> dict:
        return {"serial": self.serial, "name": self.name, "product": self.product, "online": self.online,
                "has_access_code": bool(self.access_code)}


def fetch_devices(token: str) -> List[CloudDevice]:
    """Hesaba bağlı yazıcılar (`iot-service/api/user/bind`)."""
    resp = http_request("GET", f"{API_BASE}/v1/iot-service/api/user/bind", token=token)
    _check_blocked(resp)
    if resp.status in (401, 403):
        raise CloudAuthError("Bambu Cloud oturumunun süresi dolmuş; yeniden giriş yapın.", resp.status)
    if resp.status != 200 or not isinstance(resp.data, dict):
        raise CloudError(f"Yazıcı listesi alınamadı: {_error_text(resp)}", resp.status)
    out = []
    for d in resp.data.get("devices") or []:
        if not isinstance(d, dict) or not d.get("dev_id"):
            continue
        out.append(CloudDevice(
            serial=str(d.get("dev_id")), name=str(d.get("name") or ""),
            product=str(d.get("dev_product_name") or ""), model_id=str(d.get("dev_model_name") or ""),
            online=bool(d.get("online")), access_code=str(d.get("dev_access_code") or ""),
        ))
    return out


def mqtt_username(uid: str) -> str:
    uid = str(uid or "").strip()
    return uid if uid.startswith("u_") else f"u_{uid}"


# ------------------------------------------------------------------ görevler (baskı geçmişi)


@dataclass
class CloudFilament:
    index: int  # 1'den başlar (görevdeki sıra)
    type: str
    color: str  # #RRGGBB
    weight_g: float
    tray: Optional[object] = None  # yazıcının slot numarası (0-15, 254, 255) ya da {"ams_id","slot_id"}


@dataclass
class CloudTask:
    id: str
    title: str
    status: int
    device_id: str = ""
    cover: str = ""
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    weight_g: float = 0.0
    cost_time_s: int = 0
    plate_index: int = 1
    filaments: List[CloudFilament] = field(default_factory=list)
    ams_mapping: List[object] = field(default_factory=list)

    @property
    def is_finished(self) -> bool:
        return self.status == TASK_FINISHED

    @property
    def is_failed(self) -> bool:
        return self.status == TASK_FAILED

    @property
    def is_done(self) -> bool:
        return self.status in (TASK_FINISHED, TASK_FAILED)

    @property
    def duration_s(self) -> int:
        if self.start and self.end and self.end > self.start:
            return int((self.end - self.start).total_seconds())
        return 0

    @property
    def progress(self) -> float:
        """İptal edilen görev için tahmini ilerleme: geçen süre / dilimleyici tahmini."""
        if self.is_finished:
            return 100.0
        if not self.cost_time_s or not self.duration_s:
            return 0.0
        return round(max(0.0, min(99.0, self.duration_s / self.cost_time_s * 100.0)), 1)


def _time(value) -> Optional[datetime]:
    """'2022-11-22T01:58:10Z' (kesirli saniye olabilir; Python 3.9 fromisoformat'ı katıdır)."""
    if not value:
        return None
    text = re.sub(r"\.\d+", "", str(value).strip())
    try:
        return parse_iso(text)
    except ValueError:
        return None


def _num(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def parse_task(hit: dict) -> CloudTask:
    filaments: List[CloudFilament] = []
    for i, m in enumerate(hit.get("amsDetailMapping") or [], start=1):
        if not isinstance(m, dict):
            continue
        color = m.get("sourceColor") or m.get("targetColor") or ""
        ams_id, slot_id = m.get("amsId"), m.get("slotId")
        if ams_id is not None and slot_id is not None:
            tray: Optional[object] = {"ams_id": ams_id, "slot_id": slot_id}
        else:
            tray = m.get("ams")
        filaments.append(CloudFilament(
            index=i,
            type=str(m.get("filamentType") or m.get("targetFilamentType") or "PLA"),
            color=normalize_hex(str(color)),
            weight_g=round(_num(m.get("weight")), 2),
            tray=tray,
        ))
    mapping = hit.get("amsMapping2") if isinstance(hit.get("amsMapping2"), list) else hit.get("amsMapping")
    return CloudTask(
        id=str(hit.get("id") or ""),
        title=str(hit.get("title") or hit.get("designTitle") or "Adsız Baskı").strip(),
        status=int(_num(hit.get("status"), -1)),
        device_id=str(hit.get("deviceId") or ""),
        cover=str(hit.get("cover") or ""),
        start=_time(hit.get("startTime")),
        end=_time(hit.get("endTime")),
        weight_g=round(_num(hit.get("weight")), 2),
        cost_time_s=int(_num(hit.get("costTime"))),
        plate_index=int(_num(hit.get("plateIndex"), 1)) or 1,
        filaments=filaments,
        ams_mapping=list(mapping) if isinstance(mapping, list) else [],
    )


def fetch_tasks(token: str, serial: str = "", limit: int = 20) -> List[CloudTask]:
    """Hesabın son baskı görevleri (en yeni önce). `serial` verilirse yalnızca o yazıcınınkiler."""
    params = {"limit": str(limit)}
    if serial:
        params["deviceId"] = serial
    resp = http_request("GET", f"{API_BASE}/v1/user-service/my/tasks?{urllib.parse.urlencode(params)}", token=token)
    _check_blocked(resp)
    if resp.status in (401, 403):
        raise CloudAuthError("Bambu Cloud oturumunun süresi dolmuş; Ayarlar'dan yeniden giriş yapın.", resp.status)
    if resp.status != 200 or not isinstance(resp.data, dict):
        raise CloudError(f"Baskı görevleri alınamadı: {_error_text(resp)}", resp.status)
    tasks = [parse_task(h) for h in resp.data.get("hits") or [] if isinstance(h, dict)]
    if serial:
        tasks = [t for t in tasks if not t.device_id or t.device_id == serial]
    tasks.sort(key=lambda t: t.start or UTC_MIN, reverse=True)
    return tasks


def download_cover(url: str, timeout: float = HTTP_TIMEOUT, max_bytes: int = 8 * 1024 * 1024) -> Optional[bytes]:
    """Önizleme görseli. Kapak adresi imzalı (S3) bir bağlantıdır: Authorization başlığı GÖNDERİLMEZ."""
    if not url or not url.lower().startswith("https://"):
        return None
    req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"]})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as resp:
            blob = resp.read(max_bytes + 1)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        log.warning("Bulut önizleme görseli indirilemedi: %s", exc)
        return None
    return blob if 0 < len(blob) <= max_bytes else None


def task_to_project(task: CloudTask, cover_png: Optional[bytes] = None) -> ParsedProject:
    """Bulut görevini 3MF ayrıştırıcısının çıktısıyla aynı biçime çevirir (aynı muhasebe hattı)."""
    filaments = [
        ParsedFilament(id=f.index, type=f.type, color=f.color, used_g=f.weight_g, used_m=0.0)
        for f in task.filaments
    ]
    if not filaments and task.weight_g:
        filaments = [ParsedFilament(id=1, type="PLA", color="#FFFFFF", used_g=task.weight_g, used_m=0.0)]
    project = ParsedProject(
        name=task.title,
        plate_index=task.plate_index,
        prediction_s=task.cost_time_s,
        weight_g=task.weight_g,
        filaments=filaments,
        thumbnail_png=cover_png,
        source_name=f"cloud:{task.id}",
    )
    project.sent_at = task.start
    return project


def task_tray_mapping(task: CloudTask) -> List[object]:
    """Görevin filament -> slot eşlemesi (ham MQTT `ams_mapping` biçiminde)."""
    if task.ams_mapping:
        return list(task.ams_mapping)
    return [f.tray if f.tray is not None else -1 for f in task.filaments]


def tasks_overlap(a: Tuple[Optional[datetime], Optional[datetime]], b: Tuple[Optional[datetime], Optional[datetime]],
                  slack: timedelta = timedelta(minutes=2)) -> bool:
    """İki baskı aralığı aynı baskı mı? Başlangıçlar çok yakınsa ya da aralıklar `slack`'ten fazla
    çakışıyorsa evet (yazıcı aynı anda iki baskı yapamaz)."""
    a0, a1 = a
    b0, b1 = b
    if a0 is None or b0 is None:
        return False
    if abs(a0 - b0) <= slack:
        return True
    a1, b1 = a1 or a0, b1 or b0
    return a0 + slack < b1 and b0 + slack < a1
