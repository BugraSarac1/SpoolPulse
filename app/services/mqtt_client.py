"""Bambu Lab yazıcı MQTT istemcisi: hibrit (önce yerel ağ, ulaşılamazsa Bambu Cloud).

Yerel ağ (LAN):
* `<IP>:8883`, TLS (yazıcı self-signed sertifika kullanır -> `ssl.CERT_NONE`)
* Kullanıcı `bblp`, şifre = Access Code
Bambu Cloud:
* `us.mqtt.bambulab.com:8883`, TLS (sertifika doğrulanır), kullanıcı `u_<uid>`, şifre = accessToken
Her ikisinde de abonelik `device/{SN}/report`, istek `device/{SN}/request`; rapor biçimi aynıdır.

Bulut oturumu varsa her denemede önce yerel IP kısa bir zaman aşımıyla (~3 sn) yoklanır;
ulaşılamazsa buluta bağlanılır. Buluttayken `lan_recheck_s` aralıkla yerel IP yeniden yoklanır,
erişilebilir olunca sessizce yerel ağa geri geçilir. Bağlantı koparsa üstel geri çekilme uygulanır.
"""
from __future__ import annotations

import json
import logging
import random
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

import paho.mqtt.client as mqtt

log = logging.getLogger(__name__)

MQTT_PORT = 8883
MQTT_USER = "bblp"
LAN_PROBE_TIMEOUT = 3.0  # yerel IP erişilebilir mi?
LAN_RECHECK_S = 120.0  # buluttayken yerel ağın geri gelip gelmediğine bakma aralığı

LINK_LAN = "lan"
LINK_CLOUD = "cloud"


@dataclass
class CloudCredentials:
    username: str  # u_<uid>
    token: str
    host: str = "us.mqtt.bambulab.com"
    port: int = MQTT_PORT


def probe_lan(host: str, port: int = MQTT_PORT, timeout: float = LAN_PROBE_TIMEOUT) -> bool:
    """Yazıcının yerel MQTT portu (TCP) bu ağdan erişilebilir mi? Şifre göndermez."""
    if not host:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False

CLOUD_CONNACK_MESSAGES = {
    4: "Bambu Cloud oturumu geçersiz; Ayarlar'dan yeniden giriş yapın.",
    5: "Bambu Cloud yetkilendirmesi reddedildi (oturum süresi dolmuş olabilir); yeniden giriş yapın.",
    134: "Bambu Cloud oturumu geçersiz; Ayarlar'dan yeniden giriş yapın.",
    135: "Bambu Cloud yetkilendirmesi reddedildi (oturum süresi dolmuş olabilir); yeniden giriş yapın.",
}

CONNACK_MESSAGES = {
    1: "Protokol sürümü reddedildi.",
    2: "İstemci kimliği reddedildi.",
    3: "Yazıcı MQTT servisi kullanılamıyor.",
    4: "Kullanıcı adı / Access Code hatalı.",
    5: "Yetkisiz: Access Code hatalı ya da LAN modu kapalı.",
    134: "Kullanıcı adı / Access Code hatalı.",
    135: "Yetkisiz: Access Code hatalı ya da LAN modu kapalı.",
}


class Backoff:
    """1s, 2s, 4s, ... max_delay (±%20 jitter)."""

    def __init__(self, base: float = 1.0, max_delay: float = 60.0, jitter: float = 0.2) -> None:
        self.base = base
        self.max_delay = max_delay
        self.jitter = jitter
        self.attempt = 0

    def next_delay(self) -> float:
        delay = min(self.max_delay, self.base * (2 ** self.attempt))
        self.attempt += 1
        if self.jitter:
            delay *= 1 + random.uniform(-self.jitter, self.jitter)
        return round(min(delay, self.max_delay), 2)

    def reset(self) -> None:
        self.attempt = 0


def make_tls_context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def make_cloud_tls_context() -> ssl.SSLContext:
    """Bambu Cloud gerçek bir sertifika kullanır: doğrulama açık."""
    from app.services.bambu_cloud import ssl_context

    return ssl_context()


def _new_client(client_id: str) -> mqtt.Client:
    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, protocol=mqtt.MQTTv311)
    except AttributeError:  # paho-mqtt 1.x
        return mqtt.Client(client_id=client_id, protocol=mqtt.MQTTv311)


def _rc_value(rc) -> int:
    try:
        return int(getattr(rc, "value", rc))
    except (TypeError, ValueError):
        return -1


def deep_merge(dst: dict, src: dict) -> dict:
    """Bambu P1/A1 serisi kısmi (delta) rapor gönderir; mevcut durumla birleştir.

    AMS listeleri `id` alanına göre birleştirilir.
    """
    for key, value in src.items():
        if isinstance(value, dict) and isinstance(dst.get(key), dict):
            deep_merge(dst[key], value)
        elif (
            isinstance(value, list)
            and isinstance(dst.get(key), list)
            and value
            and all(isinstance(v, dict) and "id" in v for v in value)
            and all(isinstance(v, dict) and "id" in v for v in dst[key])
        ):
            merged = [dict(v) for v in dst[key]]
            index = {str(v["id"]): i for i, v in enumerate(merged)}
            for item in value:
                i = index.get(str(item["id"]))
                if i is None:
                    index[str(item["id"])] = len(merged)
                    merged.append(dict(item))
                elif key == "tray" and set(item.keys()) == {"id"}:
                    # Boş tepsi raporu ({"id": "1"}) -> eski bilgileri temizle
                    merged[i] = dict(item)
                else:
                    merged[i] = deep_merge(merged[i], item)
            dst[key] = merged
        else:
            dst[key] = value
    return dst


class BambuMqttClient:
    def __init__(
        self,
        host: str,
        serial: str,
        access_code: str,
        on_report: Callable[[dict], None],
        on_status: Callable[[str, str], None] = lambda status, detail: None,
        backoff: Optional[Backoff] = None,
        on_failure: Callable[[int, bool], None] = lambda failures, ever_connected: None,
        cloud: Optional[Callable[[], Optional[CloudCredentials]]] = None,
        on_lan_unreachable: Callable[[], None] = lambda: None,
        lan_probe_timeout: float = LAN_PROBE_TIMEOUT,
        lan_recheck_s: float = LAN_RECHECK_S,
    ) -> None:
        self.host = host
        self.serial = serial
        self.access_code = access_code
        self.on_report = on_report
        self.on_status = on_status
        self.backoff = backoff or Backoff()
        self.on_failure = on_failure  # (art arda başarısız deneme, bu oturumda hiç bağlanıldı mı)
        self.failures = 0
        self.ever_connected = False
        self._connected_once = False
        self._stop = threading.Event()
        self._wake = threading.Event()  # bekleme süresini yarıda kes
        self._thread: Optional[threading.Thread] = None
        self._client: Optional[mqtt.Client] = None
        self.connected = False
        # Hibrit bağlantı
        self.cloud = cloud  # her denemede çağrılır: giriş / çıkış yeniden başlatma gerektirmez
        self.on_lan_unreachable = on_lan_unreachable  # buluttayken yerel IP yoklaması başarısız
        self.lan_probe_timeout = lan_probe_timeout
        self.lan_recheck_s = lan_recheck_s
        self.link = LINK_LAN  # şu anki / son deneme: lan | cloud
        self._lan_bad_until = 0.0  # yoklama geçti ama yerel oturum açılamadı: bir süre bulutu tercih et
        self._quiet = False  # sessiz geçiş: "bağlantı koptu" bildirimi gösterme
        self._target: tuple = (LINK_LAN, host, MQTT_PORT)

    @property
    def report_topic(self) -> str:
        return f"device/{self.serial}/report"

    @property
    def request_topic(self) -> str:
        return f"device/{self.serial}/request"

    # ---------------------------------------------------------------- callbacks

    def _on_connect(self, client, userdata, flags, rc, properties=None):
        code = _rc_value(rc)
        if code == 0:
            self.connected = True
            self.ever_connected = self._connected_once = True
            self.failures = 0
            self.backoff.reset()
            client.subscribe(self.report_topic, qos=0)
            self.request_full_status()
            self._quiet = False
            if self.link == LINK_CLOUD:
                self.on_status("connected", "Bambu Cloud üzerinden bağlanıldı (yerel ağ dışında)")
                log.info("MQTT bağlandı: Bambu Cloud (%s)", self._target[1])
            else:
                self.on_status("connected", "Yazıcıya yerel ağdan bağlanıldı")
                log.info("MQTT bağlandı: %s (yerel)", self._target[1])
        else:
            self.connected = False
            messages = CLOUD_CONNACK_MESSAGES if self.link == LINK_CLOUD else {}
            self.on_status("error", messages.get(code) or CONNACK_MESSAGES.get(code, f"Bağlantı reddedildi (kod {code})."))

    def _on_disconnect(self, client, userdata, *args):
        self.connected = False
        if not self._stop.is_set() and not self._quiet:
            self.on_status("disconnected", "Bağlantı koptu, yeniden bağlanılıyor…")

    def _on_message(self, client, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode("utf-8", errors="replace"))
        except ValueError:
            return
        if isinstance(payload, dict):
            try:
                self.on_report(payload)
            except Exception:  # pragma: no cover - savunma
                log.exception("Rapor işlenirken hata")

    # ---------------------------------------------------------------- yaşam döngüsü

    def _build(self, cloud: Optional[CloudCredentials] = None) -> mqtt.Client:
        client = _new_client(f"spoolpulse-{random.randint(1000, 999999)}")
        if cloud is not None:
            client.username_pw_set(cloud.username, cloud.token)
            client.tls_set_context(make_cloud_tls_context())
        else:
            client.username_pw_set(MQTT_USER, self.access_code)
            client.tls_set_context(make_tls_context())
            client.tls_insecure_set(True)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        return client

    def request_full_status(self) -> None:
        if self._client is not None:
            seq = str(int(time.time()))
            self._client.publish(
                self.request_topic,
                json.dumps({"pushing": {"sequence_id": seq, "command": "pushall"}}),
            )
            # Model + AMS türleri (product_name, ams/n3f/n3s modülleri) bu yanıttan okunur
            self._client.publish(
                self.request_topic, json.dumps({"info": {"sequence_id": seq, "command": "get_version"}}),
            )

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="bambu-mqtt", daemon=True)
        self._thread.start()

    def change_host(self, host: str) -> None:
        """Çalışan istemciyi beklemeden yeni adrese bağlar."""
        self.host = host
        self.failures = 0
        self.backoff.reset()
        self._wake.set()
        client = self._client
        if client is not None:
            try:
                client.disconnect()
            except Exception:
                pass

    def reconnect(self, quiet: bool = False) -> None:
        """Mevcut bağlantıyı bırakıp hedefi (LAN / bulut) yeniden seç (ör. bulut girişi / çıkışı)."""
        self.failures = 0
        self.backoff.reset()
        self._lan_bad_until = 0.0
        self._quiet = quiet and self.connected
        self._wake.set()
        client = self._client
        if client is not None:
            try:
                client.disconnect()
            except Exception:
                pass

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        client = self._client
        if client is not None:
            try:
                client.disconnect()
            except Exception:
                pass
        if self._thread:
            self._thread.join(timeout=5)
        self.connected = False

    def _cloud_credentials(self) -> Optional[CloudCredentials]:
        if self.cloud is None:
            return None
        try:
            return self.cloud()
        except Exception:  # pragma: no cover - savunma
            log.exception("Bulut bilgileri okunamadı")
            return None

    def _error(self, detail: str) -> None:
        if self._quiet:
            log.info("Yerel ağa geçiş başarısız: %s", detail)  # sessiz geçiş: rozet "Bağlı" kalır, bulut denenir
            return
        self.on_status("error", detail)

    def _choose_target(self) -> tuple:
        """(link, host, port, cloud_credentials). Bulut oturumu yoksa davranış eskisiyle aynı: doğrudan LAN."""
        cloud = self._cloud_credentials()
        if cloud is None:
            return LINK_LAN, self.host, MQTT_PORT, None
        if time.monotonic() >= self._lan_bad_until and probe_lan(self.host, MQTT_PORT, self.lan_probe_timeout):
            return LINK_LAN, self.host, MQTT_PORT, None
        return LINK_CLOUD, cloud.host, cloud.port, cloud

    def _run(self) -> None:
        while not self._stop.is_set():
            host = self.host
            self._connected_once = False  # bu denemede oturum açılabildi mi
            switching = self._quiet
            link, target, port, cloud = self._choose_target()
            self.link = link
            self._target = (link, target, port)
            if not switching:
                where = "Bambu Cloud" if link == LINK_CLOUD else f"{target}:{port}"
                self.on_status("connecting", f"{where} bağlanılıyor…")
            next_lan_check = time.monotonic() + self.lan_recheck_s
            back_to_lan = False
            try:
                self._client = self._build(cloud) if cloud is not None else self._build()
                self._client.connect(target, port, keepalive=30)
                while not self._stop.is_set():
                    rc = self._client.loop(timeout=1.0)
                    if _rc_value(rc) != 0:
                        break
                    if link == LINK_CLOUD and time.monotonic() >= next_lan_check:
                        next_lan_check = time.monotonic() + self.lan_recheck_s
                        if probe_lan(self.host, MQTT_PORT, self.lan_probe_timeout):
                            log.info("Yerel ağ yeniden erişilebilir (%s): buluttan yerel ağa geçiliyor", self.host)
                            back_to_lan = self._quiet = True
                            break
                        self.on_lan_unreachable()
            except (socket.timeout, TimeoutError):
                self._error("Bambu Cloud'a ulaşılamadı (zaman aşımı). Ağ 8883 portunu engelliyor olabilir."
                            if link == LINK_CLOUD else "Yazıcıya ulaşılamadı (zaman aşımı). IP adresini kontrol edin.")
            except ConnectionRefusedError:
                self._error("Bambu Cloud bağlantıyı reddetti." if link == LINK_CLOUD
                            else "Bağlantı reddedildi. Yazıcıda LAN modu açık mı?")
            except ssl.SSLError as exc:
                self._error(f"TLS hatası: {exc}")
            except OSError as exc:
                self._error(f"Ağ hatası: {exc}")
            except Exception as exc:  # pragma: no cover
                log.exception("MQTT döngü hatası")
                self._error(f"Beklenmeyen hata: {exc}")
            finally:
                self.connected = False
                try:
                    if self._client is not None:
                        self._client.disconnect()
                except Exception:
                    pass
            if self._stop.is_set():
                break
            if back_to_lan or (self._quiet and self._wake.is_set()):
                self._wake.clear()
                continue  # sessiz geçiş: beklemeden yeniden seç
            if not self._connected_once and link == LINK_LAN and self._cloud_credentials() is not None:
                # Port açık ama yazıcıyla oturum açılamadı (başka cihaz / reddedildi): bir süre bulutu kullan
                self._lan_bad_until = time.monotonic() + self.lan_recheck_s
                self._quiet = False
                continue
            self._quiet = False
            if not self._connected_once and host == self.host:
                self.failures += 1
                self.on_failure(self.failures, self.ever_connected)
            delay = self.backoff.next_delay()
            self.on_status("disconnected", f"{delay:.0f} sn sonra yeniden denenecek")
            self._wake.wait(delay)
            self._wake.clear()


def check_mqtt_connection(host: str, serial: str, access_code: str, timeout: float = 8.0) -> dict:
    """Tek seferlik bağlantı testi. {'ok': bool, 'message': str} döner."""
    if not host or not serial or not access_code:
        return {"ok": False, "message": "IP, Seri Numarası ve Access Code alanlarının hepsi gerekli."}

    result = {"connected": None, "report": False, "rc": None}
    got_report = threading.Event()
    connected_evt = threading.Event()

    client = _new_client(f"spoolpulse-test-{random.randint(1000, 9999)}")
    client.username_pw_set(MQTT_USER, access_code)
    client.tls_set_context(make_tls_context())
    client.tls_insecure_set(True)

    def on_connect(c, u, f, rc, p=None):
        result["rc"] = _rc_value(rc)
        result["connected"] = result["rc"] == 0
        connected_evt.set()
        if result["connected"]:
            c.subscribe(f"device/{serial}/report")
            c.publish(
                f"device/{serial}/request",
                json.dumps({"pushing": {"sequence_id": "1", "command": "pushall"}}),
            )

    def on_message(c, u, msg):
        result["report"] = True
        got_report.set()

    client.on_connect = on_connect
    client.on_message = on_message
    try:
        sock_timeout = socket.getdefaulttimeout()
        socket.setdefaulttimeout(timeout)
        try:
            client.connect(host, MQTT_PORT, keepalive=15)
        finally:
            socket.setdefaulttimeout(sock_timeout)
        client.loop_start()
        if not connected_evt.wait(timeout):
            return {"ok": False, "message": "MQTT: Yazıcı yanıt vermedi (zaman aşımı)."}
        if not result["connected"]:
            return {
                "ok": False,
                "message": "MQTT: " + CONNACK_MESSAGES.get(result["rc"], f"Bağlantı reddedildi (kod {result['rc']})."),
            }
        if not got_report.wait(timeout):
            return {
                "ok": False,
                "message": "MQTT: Bağlantı başarılı ancak rapor gelmedi. Seri Numarası hatalı olabilir.",
            }
        return {"ok": True, "message": "MQTT: Bağlantı başarılı, yazıcı durumu alındı."}
    except (socket.timeout, TimeoutError):
        return {"ok": False, "message": f"MQTT: {host}:{MQTT_PORT} adresine ulaşılamadı (zaman aşımı). IP doğru mu, aynı ağda mısınız?"}
    except ConnectionRefusedError:
        return {"ok": False, "message": "MQTT: Bağlantı reddedildi. Yazıcıda 'LAN Only' / LAN modu açık mı?"}
    except ssl.SSLError as exc:
        return {"ok": False, "message": f"MQTT: TLS el sıkışma hatası: {exc}"}
    except OSError as exc:
        return {"ok": False, "message": f"MQTT: Ağ hatası: {exc}"}
    finally:
        try:
            client.loop_stop()
            client.disconnect()
        except Exception:
            pass
