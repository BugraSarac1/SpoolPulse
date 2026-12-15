"""Yazıcı orkestrasyonu: Gerçek (MQTT+FTPS, ev ağı dışında Bambu Cloud) veya Simülasyon modu.

Gerçek modda bağlantı hibrittir: önce yerel ağ, ulaşılamazsa Bambu Cloud MQTT. Bulut modunda
yerel FTPS (990) çalışmadığı için baskı önizlemesi / gramaj / AMS eşlemesi Bambu Cloud HTTPS
API'sinden (my/tasks) alınır; bu senkronizasyon MQTT 8883 engellense bile çalışır.

Her iki modda da raporlar aynı hattan geçer:
    rapor -> deep_merge -> AMS senkronizasyonu/eşleştirme -> durum makinesi -> SSE
"""
from __future__ import annotations

import copy
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import List, Optional

from app.config import AppConfig
from app.database import session_scope
from app.models import AmsSlot, PrintJob, Spool, utcnow
from app.services import ams as ams_service
from app.services import jobs as job_service
from app.services import bambu_cloud, discovery, print_history, printer_models, settings_service
from app.services.events import EventBus
from app.services.ftps_client import BambuFTPS, RemoteFile, describe_error, select_active_3mf
from app.services.mqtt_client import LINK_CLOUD, LINK_LAN, BambuMqttClient, CloudCredentials, deep_merge
from app.services.print_tracker import MISSED_END_NOTE, TERMINAL_OK, PrintTracker, print_id
from app.services.simulator import PROJECT_NAMES, PrinterSimulator
from app.services.studio_cache import find_sent_package, package_time
from app.services.threemf_builder import FilamentSpec, build_3mf
from app.services.threemf_parser import ParsedProject, ThreeMFError, active_plate_index, parse_3mf
from app.timeutil import as_utc, iso_utc

log = logging.getLogger(__name__)

AUTO_SYNC_LIMIT = 10
AUTO_SYNC_MIN_INTERVAL_S = 60.0  # kısa kopmalarda her yeniden bağlanışta tekrar tarama
FIRST_REPORT_WAIT_S = 20.0
DISCOVERY_AFTER_FAILURES = 2  # bağlantı koptuktan sonra; açılışta ilk başarısız denemede aranır
SCAN_MIN_INTERVAL_S = 600.0  # yazıcı kapalıyken ağ sürekli taranmasın (SSDP dinlemesi her denemede yapılır)
LATE_START_ERROR = timedelta(minutes=10)  # yüzdeden hesaplanan başlangıcın hata payı
LATE_START_WINDOW = timedelta(minutes=45)  # gönderim -> ilk katman (ısınma, tabla ölçümü)
CLOUD_SYNC_INTERVAL_S = 300.0  # ev ağı dışındayken Bambu Cloud görev listesine bakma aralığı
CLOUD_SYNC_LIMIT = 20
CLOUD_TASK_RETRIES = 4  # yeni başlayan baskı görev listesine birkaç saniye geç düşebilir
CLOUD_TASK_RETRY_S = 15.0
PASSIVE_DISCOVERY_INTERVAL_S = 600.0  # buluttayken yazıcının yeni IP'sini SSDP ile dinleme aralığı
CLOUD_SYNC_NOTE = "Bambu Cloud üzerinden senkronize edildi (ev ağı dışındayken)."
CLOUD_END_NOTE = "Bitiş Bambu Cloud görev kaydından alındı (yazıcıyla canlı bağlantı yoktu)."


def spool_brief(spool: Optional[Spool]) -> Optional[dict]:
    if spool is None:
        return None
    return {
        "id": spool.id,
        "label": spool.label,
        "brand": spool.brand,
        "material": spool.material,
        "color_name": spool.color_name,
        "color_hex": spool.color_hex,
        "remaining_g": round(spool.remaining_g, 1),
        "initial_weight_g": spool.initial_weight_g,
        "remaining_pct": spool.remaining_pct,
        "is_critical": spool.is_critical,
        "status": spool.status,
    }


def _reported_units(data: dict) -> Optional[set]:
    """Rapordaki AMS ünite kimlikleri (metin); rapor AMS listesi içermiyorsa None."""
    ams = data.get("ams") if isinstance(data, dict) else None
    units = ams.get("ams") if isinstance(ams, dict) else None
    if not isinstance(units, list):
        return None
    return {str(u.get("id")) for u in units if isinstance(u, dict) and u.get("id") is not None}


class PrinterManager:
    def __init__(self, session_factory, config: AppConfig, bus: EventBus) -> None:
        self.session_factory = session_factory
        self.config = config
        self.bus = bus
        self._lock = threading.RLock()
        self.state: dict = {}
        self.mode = "simulation"
        self.connection = "disconnected"
        self.connection_detail = ""
        self.last_update: Optional[datetime] = None
        self.simulator: Optional[PrinterSimulator] = None
        self.mqtt: Optional[BambuMqttClient] = None
        self.tracker = PrintTracker(
            session_factory,
            config,
            source_provider=lambda: "simulation" if self.mode == "simulation" else "printer",
            on_job_started=self._on_job_started,
        )
        self._last_status_publish = 0.0
        self.last_project_file: dict = {}
        self._fetched_job_id: Optional[int] = None
        self._sync_lock = threading.Lock()  # FTPS senkronizasyonu ve kurtarma aynı baskıyı iki kez eklemesin
        self._auto_lock = threading.Lock()
        self._auto_requested = False
        self._auto_running = False
        self._auto_ok_at: Optional[float] = None
        self._first_report = threading.Event()
        self._stopping = threading.Event()
        self._finish_checked: Optional[tuple] = None
        self._discovery_lock = threading.Lock()
        self._scanned_at: Optional[float] = None
        self._passive_at: Optional[float] = None
        self._cloud_wake = threading.Event()
        self._cloud_thread: Optional[threading.Thread] = None
        self._cloud_lock = threading.Lock()
        self.cloud_sync_interval_s = CLOUD_SYNC_INTERVAL_S
        self.cloud_retry_s = CLOUD_TASK_RETRY_S
        self.last_cloud_sync: Optional[datetime] = None
        self.last_cloud_message = ""
        self.model = printer_models.Detection(None)  # tespit edilen yazıcı modeli
        self.ams_types: dict = {}  # AMS ünite kimliği -> AMS | AMS Lite | AMS 2 Pro | AMS HT

    # ---------------------------------------------------------------- yaşam döngüsü

    def settings(self):
        with session_scope(self.session_factory) as s:
            return settings_service.effective(s, self.config)

    def _ftps(self, eff) -> BambuFTPS:
        model = self.model.model
        return BambuFTPS(eff.printer_ip, eff.access_code, search_dirs=model.ftps_dirs if model else None)

    def refresh_model(self, eff=None) -> printer_models.Detection:
        """Ayarlar / yazıcı yanıtı değişince modeli yeniden belirle."""
        eff = eff or self.settings()
        detection = settings_service.model_detection(eff)
        if detection.model is None and self.mode == "simulation":
            detection = printer_models.Detection(printer_models.MODELS["X1C"], "simulation")
        self.model = detection
        return detection

    def _on_version_info(self, info: dict) -> None:
        """MQTT `get_version` yanıtı: yazıcı modelini ve AMS türlerini öğren."""
        modules = info.get("module") if isinstance(info.get("module"), list) else []
        types = printer_models.ams_unit_types(modules)
        if types:
            self.ams_types = types
        model = printer_models.from_modules(modules)
        if model is None:
            return
        value = model.key if model.known else model.name
        with session_scope(self.session_factory) as s:
            changed = settings_service.get_value(s, "printer_model_reported") != value
            if changed:
                settings_service.set_value(s, "printer_model_reported", value)
        before = self.model.model.key if self.model.model else ""
        self.refresh_model()
        if changed:
            log.info("Yazıcı modeli tespit edildi: %s", model.display_name)
            if self.model.source == printer_models.SOURCE_PRINTER and before != model.key:
                self.bus.toast(f"Yazıcı modeli tespit edildi: {model.display_name}", "info")
            self.bus.publish("settings_changed")
        self.publish_status(force=True)

    def start(self) -> None:
        eff = self.settings()
        self._stopping.clear()
        self._first_report.clear()
        self._auto_ok_at = None
        self._finish_checked = None
        self.mode = "simulation" if eff.simulation else "real"
        self.refresh_model(eff)
        with self._lock:
            self.state = {}
            if eff.simulation:
                self.mode = "simulation"
                self.connection = "simulation"
                self.connection_detail = eff.simulation_forced_reason or "Simülasyon modu açık"
                self.simulator = PrinterSimulator(emit=self.ingest, on_status=self._on_sim_status)
                self.simulator.start()
            else:
                self.mode = "real"
                self.connection = "connecting"
                self.connection_detail = f"{eff.printer_ip} adresine bağlanılıyor…"
                self.mqtt = BambuMqttClient(
                    eff.printer_ip,
                    eff.printer_serial,
                    eff.access_code,
                    on_report=self.ingest,
                    on_status=self._on_connection_status,
                    on_failure=self._on_connect_failure,
                    cloud=self.cloud_credentials,
                    on_lan_unreachable=self._on_lan_unreachable,
                )
                self.mqtt.start()
        self.publish_status(force=True)
        self.request_auto_sync()
        if self.mode == "real" and eff.has_cloud:
            self._ensure_cloud_loop()

    def stop(self) -> None:
        self._stopping.set()
        self._first_report.set()  # bekleyen senkronizasyonu uyandır
        self._cloud_wake.set()
        sim, client = self.simulator, self.mqtt
        self.simulator = None
        self.mqtt = None
        if sim:
            sim.stop()
        if client:
            client.stop()

    def restart(self) -> None:
        self.stop()
        self.tracker.reset()
        # Yarım kalan running iş varsa tracker yeniden sahiplenebilsin
        self.tracker._restore()
        self.start()

    def _on_sim_status(self, status: str, detail: str) -> None:
        """Simülatördeki elektrik kesintisi: bağlantı rozeti gerçek yazıcıdaki gibi değişsin."""
        self.connection = status
        self.connection_detail = detail
        self.publish_status(force=True)

    def _on_connection_status(self, status: str, detail: str) -> None:
        self.connection = status
        self.connection_detail = detail
        self.publish_status(force=True)
        if status == "connected":
            self._scanned_at = None
            if self.link == LINK_CLOUD:
                self._cloud_wake.set()  # FTPS'e ulaşılamaz: geçmiş buluttan
            else:
                self.request_auto_sync()

    @property
    def link(self) -> str:
        """Bağlı olunan yol: lan | cloud | "" (bağlı değil / simülasyon)."""
        client = self.mqtt
        if self.mode != "real" or client is None or not getattr(client, "connected", False):
            return ""
        return getattr(client, "link", LINK_LAN)

    # ---------------------------------------------------------------- Bambu Cloud

    def cloud_credentials(self) -> Optional[CloudCredentials]:
        """MQTT thread'i her bağlantı denemesinde çağırır: giriş / çıkış yeniden başlatma gerektirmez."""
        eff = self.settings()
        if not eff.has_cloud:
            return None
        return CloudCredentials(bambu_cloud.mqtt_username(eff.cloud_uid), eff.cloud_token, bambu_cloud.MQTT_HOST)

    def cloud_changed(self, logged_in: bool) -> None:
        """Ayarlar'dan giriş / çıkış yapıldı."""
        client = self.mqtt
        if client is not None:
            if logged_in and not client.connected:
                client.reconnect()  # bekleme süresini kes, bulutu dene
            elif not logged_in and client.link == LINK_CLOUD:
                client.reconnect()  # buluttan çık, yalnızca yerel ağ
        if logged_in and self.mode == "real":
            self._ensure_cloud_loop()
        self.publish_status(force=True)

    def _ensure_cloud_loop(self) -> None:
        self._cloud_wake.set()
        thread = self._cloud_thread
        if thread is not None and thread.is_alive():
            return
        self._cloud_thread = threading.Thread(target=self._cloud_loop, daemon=True, name="cloud-sync")
        self._cloud_thread.start()

    def _on_lan_unreachable(self) -> None:
        """Buluttayken yerel IP yoklaması başarısız: evde IP değişmiş olabilir -> SSDP'yi pasifçe dinle
        (ağ taraması YAPILMAZ: okul / iş ağında port taraması istenmez)."""
        now = time.monotonic()
        if self._passive_at is not None and now - self._passive_at < PASSIVE_DISCOVERY_INTERVAL_S:
            return
        self._passive_at = now
        threading.Thread(target=self._auto_discover, kwargs={"passive": True}, daemon=True, name="discovery").start()

    # ---------------------------------------------------------------- yazıcı IP keşfi

    def _on_connect_failure(self, failures: int, ever_connected: bool) -> None:
        """MQTT thread'inden: kayıtlı adrese ulaşılamıyor, yazıcı başka IP almış olabilir."""
        if self.mode == "real" and failures >= (DISCOVERY_AFTER_FAILURES if ever_connected else 1):
            if self.settings().has_cloud:
                # Ev ağı dışında olabiliriz: okul / iş ağında port taraması yapma, yalnızca SSDP dinle
                self._on_lan_unreachable()
                return
            threading.Thread(target=self._auto_discover, daemon=True, name="discovery").start()

    def _auto_discover(self, passive: bool = False) -> None:
        if not self._discovery_lock.acquire(blocking=False):
            return  # arama zaten sürüyor
        try:
            eff = self.settings()
            scan = not passive and (self._scanned_at is None or time.monotonic() - self._scanned_at >= SCAN_MIN_INTERVAL_S)
            if scan:
                self._scanned_at = time.monotonic()
                log.info("%s adresine ulaşılamıyor, yazıcı ağda aranıyor…", eff.printer_ip)
            found = discovery.discover(eff.printer_serial, eff.access_code, hint=eff.printer_ip, scan=scan)
            client = self.mqtt
            if not found.ok or self._stopping.is_set() or client is None:
                return
            if client.connected and client.link == LINK_LAN:
                return
            self.apply_discovered_ip(found.ip, eff)
        except Exception:
            log.exception("Yazıcı keşfi hatası")
        finally:
            self._discovery_lock.release()

    def apply_discovered_ip(self, ip: str, searched) -> bool:
        """Bulunan IP'yi kaydeder ve canlı bağlantıyı taşır. Adres değiştiyse True.

        `searched`: aramanın yapıldığı ayarlar; bu sırada kullanıcı ayarları değiştirdiyse dokunulmaz.
        FTPS her bağlantıda güncel ayarı okur, ayrıca taşınması gerekmez.
        """
        with session_scope(self.session_factory) as s:
            current = settings_service.effective(s, self.config)
            if (current.printer_ip, current.printer_serial) != (searched.printer_ip, searched.printer_serial):
                return False
            if current.printer_ip == ip:
                return False
            settings_service.save_printer_ip(s, self.config, ip)
        log.info("Yazıcının yeni IP adresi: %s -> %s", current.printer_ip or "-", ip)
        client = self.mqtt
        if client is not None:
            client.change_host(ip)
        self.bus.toast(f"Yazıcının yeni IP adresi otomatik bulundu: {ip}", "success")
        self.bus.publish("settings_changed")
        return True

    # ---------------------------------------------------------------- rapor hattı

    def ingest(self, report: dict) -> List[str]:
        """Ham MQTT raporunu işler (MQTT/sim thread'lerinden çağrılır)."""
        info = report.get("info") if isinstance(report, dict) else None
        if isinstance(info, dict) and info.get("command") == "get_version":
            try:
                self._on_version_info(info)
            except Exception:  # pragma: no cover - savunma
                log.exception("get_version yanıtı işlenemedi")
            return []
        data = report.get("print") if isinstance(report, dict) else None
        if not isinstance(data, dict):
            return []
        cmd = data.get("command")
        if cmd == "project_file":
            # Baskı başlatma komutunun yankısı: filament -> AMS slot eşlemesi burada gelir.
            if isinstance(data.get("ams_mapping"), list) or isinstance(data.get("ams_mapping2"), list):
                with self._lock:
                    for key in ("ams_mapping", "ams_mapping2"):
                        if isinstance(data.get(key), list):
                            self.state[key] = list(data[key])
                        else:
                            self.state.pop(key, None)
                    self.last_project_file = {
                        k: data.get(k)
                        for k in ("subtask_name", "param", "url", "ams_mapping", "ams_mapping2", "use_ams")
                    }
            return []
        if cmd not in (None, "push_status"):
            return []
        with self._lock:
            deep_merge(self.state, copy.deepcopy(data))
            # `ams.ams` listesi geldiğinde tam listedir (Bambu Studio da böyle okur): listede olmayan
            # üniteler sökülmüştür. deep_merge kimliğe göre birleştirdiği için onları burada çıkarırız.
            present = _reported_units(data)
            if present is not None:
                self.state["ams"]["ams"] = [u for u in self.state["ams"].get("ams") or []
                                            if isinstance(u, dict) and str(u.get("id")) in present]
            self.last_update = utcnow()
            merged = self.state
            ams_changed = []
            if "ams" in data or "vt_tray" in data or "vir_slot" in data:
                with session_scope(self.session_factory) as s:
                    eff = settings_service.effective(s, self.config)
                    if present is not None:
                        ams_service.detach_missing_units(s, [int(i) for i in present if i.isdigit()],
                                                         eff.match_tolerance)
                    changed = ams_service.sync_trays(s, ams_service.extract_trays(merged), eff.match_tolerance)
                    ams_changed = []
                    for c in changed:
                        if getattr(c, "restored", False):
                            continue  # kesinti sonrası aynı makara geri bağlandı: kullanıcıyı rahatsız etme
                        spool = s.get(Spool, c.spool_id) if c.spool_id else None
                        ams_changed.append((c.label, c.match_status, spool.label if spool else ""))
            events = self.tracker.process(merged)
            if {"job_finished", "job_failed"} & set(events) and not {"job_started", "job_resumed"} & set(events):
                # Bir sonraki baskı (örn. SD karttan) eski eşlemeyi devralmasın.
                self.state.pop("ams_mapping", None)
                self.state.pop("ams_mapping2", None)
            self._resume_fetch(merged)
            self._check_missed_finish(merged)
        if merged.get("gcode_state"):
            self._first_report.set()

        for label, status, spool_label in ams_changed:
            where = "Harici Makara" if label.startswith("Harici") else f"AMS {label}"
            if status == "matched":
                self.bus.toast(f"{where}: '{spool_label}' makarası otomatik bağlandı.", "success")
            elif status == "choose":
                self.bus.toast(f"{where}: Birden fazla uygun makara var, seçim gerekli.", "warning")
            elif status == "nomatch":
                self.bus.toast(f"{where}: Envanterde eşleşen makara bulunamadı.", "warning")
            elif status == ams_service.STATUS_NEW_SPOOL:
                self.bus.toast(f"{where}: Yeni makara takıldı (envanterdeki aynı renk makara başka slotta ya da bitmiş). "
                               "Slot kartından '+ Yeni Makara Ekle' ile ekleyin.", "warning")
        if "job_started" in events:
            self.bus.toast("Yeni baskı algılandı.", "info")
        if "job_refill" in events and self.tracker.last_refill:
            ev = self.tracker.last_refill
            self.bus.toast(f"Auto-Refill: {ev.get('from')} bitti, {ev.get('to')} slotundaki yedek makaraya geçildi.", "info")
        if "job_resumed" in events:
            self.bus.toast(
                "Yazıcı kesinti sonrası baskıya devam ediyor: kayıt yeniden açıldı, düşülen gramaj iade edildi; "
                "bitince her makaradan yeniden düşülecek.", "info")
        if "job_finished" in events:
            self.bus.toast(self._settled_message("Baskı tamamlandı"), "success")
        if "job_failed" in events:
            self.bus.toast(self._settled_message("Baskı iptal edildi / başarısız; orantılı gramaj"), "warning")
        if {"job_started", "job_resumed", "job_finished", "job_failed", "job_ams_bound", "job_refill"} & set(events):
            self.bus.publish("jobs_changed")
            self.bus.publish("spools_changed")
        self.publish_status(force=bool(events or ams_changed))
        return events

    def _settled_message(self, prefix: str) -> str:
        """Bitiş bildirimi: kaç makaradan ayrı ayrı düşüldü, kaç renk atanmamış kaldı."""
        job_id = self.tracker.last_finalized_job_id
        try:
            with session_scope(self.session_factory) as s:
                job = s.get(PrintJob, job_id) if job_id else None
                if job is None or not job.filaments:
                    return f"{prefix}; gramaj verisi yok, baskı detayından girin."
                spools = {f.spool_id for f in job.filaments if f.spool_id and f.deducted_g}
                deducted = round(sum(f.deducted_g for f in job.filaments), 1)
                missing = sum(1 for f in job.filaments if f.is_unassigned)
        except Exception:  # pragma: no cover - savunma
            log.exception("Bitiş özeti hazırlanamadı")
            return prefix + "."
        msg = f"{prefix}: {deducted:g} g, {len(spools)} makaradan ayrı ayrı düşüldü."
        if missing:
            msg += f" {missing} renk atanmamış — baskı detayından tek tıkla atayın."
        return msg

    def _resume_fetch(self, data: dict) -> None:
        """Uygulama baskı sürerken yeniden başladıysa eksik kalan 3MF verisini bir kez daha ara."""
        job_id = self.tracker.active_job_id
        if self.mode != "real" or job_id is None or job_id == self._fetched_job_id:
            return
        if (data.get("subtask_name") or "").strip() != self.tracker.task_key:
            return
        with session_scope(self.session_factory) as s:
            job = s.get(PrintJob, job_id)
            complete = job is None or (job.thumbnail and any(u.planned_g for u in job.filaments))
        if complete:
            self._fetched_job_id = job_id
        else:
            self._on_job_started(job_id, dict(data))

    def _on_job_started(self, job_id: int, data: dict) -> None:
        self._fetched_job_id = job_id
        threading.Thread(target=self._fetch_project, args=(job_id, data), daemon=True, name="fetch-3mf").start()

    def _fetch_project(self, job_id: int, data: dict) -> None:
        parsed: Optional[ParsedProject] = None
        cloud_task: Optional[bambu_cloud.CloudTask] = None
        gcode_file = data.get("gcode_file") or ""
        # 'Metadata/plate_3.gcode' veya 'X_plate_3' -> 3; yoksa parse_3mf arşivden bulur.
        plate = active_plate_index(gcode_file, data.get("subtask_name"))
        try:
            if self.mode == "simulation" and self.simulator and self.simulator.current_3mf:
                parsed = parse_3mf(self.simulator.current_3mf, plate_index=plate, source_name=gcode_file)
            elif self.mode == "real":
                parsed = self._studio_project(job_id, data, plate)
                if parsed is None and self.link == LINK_CLOUD:
                    # Ev ağı dışında: yerel FTPS'e ulaşılamaz, önizleme + gramaj + AMS eşlemesi buluttan
                    parsed, cloud_task = self._cloud_project(job_id, data)
                    if parsed is None:
                        raise RuntimeError("Bambu Cloud'da bu baskının görevi bulunamadı (SD karttan başlatılmış olabilir)")
                elif parsed is None:
                    try:
                        parsed = self._download_active_project(data, plate)
                    except Exception as exc:
                        # SD kartta dosya yok (ör. Bambu Handy ile buluttan gönderildi): bulutu dene
                        try:
                            parsed, cloud_task = self._cloud_project(job_id, data, retries=1)
                        except Exception as cloud_exc:
                            log.info("Bulut yedeği de başarısız: %s", cloud_exc)
                        if parsed is None:
                            raise exc
        except Exception as exc:
            log.warning("3MF alınamadı: %s", exc)
            self.bus.toast(f"Baskı dosyası alınamadı: {exc}. Baskı bitince 'Atanmamış' olarak işaretlenecek.", "warning")
        if parsed is None:
            return
        with self.tracker._lock, session_scope(self.session_factory) as s:
            job = s.get(PrintJob, job_id)
            if job is None:
                return
            job_service.attach_project(s, job, parsed, self.config.thumbnails_dir, settings_service.effective(s, self.config))
            if cloud_task is not None:
                job.cloud_task_id = cloud_task.id
            sent_at = as_utc(parsed.sent_at)
            if data.get("_late") and sent_at and -LATE_START_ERROR <= job.started_at - sent_at <= LATE_START_WINDOW:
                job.started_at = sent_at  # başlangıcı görmedik: yüzdeden tahmin yerine gerçek gönderim anı
        with self.tracker._lock:
            if self.tracker.active_job_id == job_id:
                if cloud_task is not None and not self.tracker.ams_mapping:
                    # Yazıcının eşlemesi MQTT'de görülmediyse bulut görevindeki eşleme kullanılır
                    self._adopt_cloud_mapping(cloud_task)
                self.tracker.bind_ams()  # 3MF planını gerçekten kullanılan AMS slotlarına bağla
        self.bus.publish("jobs_changed")
        self.bus.publish("spools_changed")
        self.publish_status(force=True)

    def _studio_project(self, job_id: int, data: dict, plate: Optional[int]) -> Optional[ParsedProject]:
        """Baskı bu bilgisayardaki Bambu Studio'dan gönderildiyse paketi oradan okur.

        FTPS'ten önce denenir: zaman ve plaka doğrulandığı için, SD kartta kalmış aynı adlı
        eski bir dilimlemeden daha güvenilirdir.
        """
        with session_scope(self.session_factory) as s:
            job = s.get(PrintJob, job_id)
            started_at = job.started_at if job else None
        if started_at is None:
            return None
        if data.get("_late"):
            started_at += LATE_START_ERROR
        return self._read_studio_package(data.get("subtask_name") or "", plate, started_at)

    def _download_active_project(self, data: dict, plate: Optional[int]) -> Optional[ParsedProject]:
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            eff = self.settings()  # denemeler arasında yazıcının IP'si değişmiş olabilir
            try:
                with self._ftps(eff) as ftp:
                    path = ftp.find_active_3mf(data.get("subtask_name") or "", data.get("gcode_file") or "")
                    if not path:
                        raise FileNotFoundError(
                            "Yazıcının SD kartında bu baskının .3mf dosyası yok (bulut / dahili bellekten "
                            "baskı ya da 'SD karta kaydet' kapalı olabilir)"
                        )
                    modified = ftp._mdtm(path)
                    blob = ftp.download(path)
                parsed = parse_3mf(blob, plate_index=plate, source_name=path)
                parsed.sent_at = parsed.file_mtime = modified
                return parsed
            except FileNotFoundError:
                raise
            except Exception as exc:
                last_exc = exc
                time.sleep(3 * (attempt + 1))
        raise RuntimeError(describe_error(last_exc) if last_exc else "FTPS hatası")

    def _adopt_cloud_mapping(self, task: "bambu_cloud.CloudTask") -> None:
        from app.services.print_tracker import _ams_mapping

        raw = bambu_cloud.task_tray_mapping(task)
        if not any(v not in (None, -1, 255) for v in raw):
            return
        with self._lock:
            self.state["ams_mapping"] = list(raw)
            self.tracker.ams_mapping = _ams_mapping(self.state)

    def _cloud_project(self, job_id: int, data: dict, retries: Optional[int] = None):
        """Sürmekte olan baskının Bambu Cloud görevi: (ParsedProject, CloudTask) ya da (None, None)."""
        with session_scope(self.session_factory) as s:
            job = s.get(PrintJob, job_id)
            started_at = job.started_at if job else None
        name = (data.get("subtask_name") or "").strip()
        task_id = str(data.get("task_id") or "").strip()
        for attempt in range(retries or CLOUD_TASK_RETRIES):
            if attempt:
                if self._stopping.wait(self.cloud_retry_s):
                    return None, None
            eff = self.settings()
            if not eff.has_cloud:
                return None, None
            tasks = bambu_cloud.fetch_tasks(eff.cloud_token, eff.printer_serial, limit=10)
            task = self._match_running_task(tasks, task_id, name, started_at)
            if task is not None:
                cover = bambu_cloud.download_cover(task.cover)
                log.info("Baskı verisi Bambu Cloud'dan alındı: %s (%s g)", task.title, task.weight_g)
                return bambu_cloud.task_to_project(task, cover), task
        return None, None

    @staticmethod
    def _match_running_task(tasks, task_id: str, name: str, started_at: Optional[datetime]):
        if task_id and task_id not in ("0", "-1"):
            for t in tasks:
                if t.id == task_id:
                    return t
        window = LATE_START_WINDOW + LATE_START_ERROR
        for t in tasks:
            if t.is_done or t.start is None:
                continue
            near = started_at is None or abs(t.start - started_at) <= window
            if near and (not name or print_history._key(t.title) == print_history._key(name)):
                return t
        running = [t for t in tasks if not t.is_done and t.start is not None
                   and (started_at is None or abs(t.start - started_at) <= window)]
        return running[0] if len(running) == 1 else None

    def _cloud_loop(self) -> None:
        """Ev ağı dışındayken geçmişi Bambu Cloud HTTPS API'sinden tamamlar (8883 engelli olsa bile)."""
        # Açılışta önce yerel bağlantıya fırsat ver: evdeyken geçmiş FTPS'ten gelir
        self._first_report.wait(FIRST_REPORT_WAIT_S)
        while not self._stopping.is_set():
            self._cloud_wake.wait(self.cloud_sync_interval_s)
            self._cloud_wake.clear()
            if self._stopping.is_set() or self.mode != "real":
                return
            if self.link == LINK_LAN:
                continue  # yerel ağdayken MQTT + FTPS yeterli
            if not self.settings().has_cloud:
                continue
            try:
                result = self.sync_from_cloud(automatic=True)
            except Exception:
                log.exception("Bambu Cloud senkronizasyonu hatası")
                continue
            log.info("Bambu Cloud senkronizasyonu: %s", result["message"])
            if result.get("imported") or result.get("closed"):
                n = len(result.get("imported") or []) + len(result.get("closed") or [])
                self.bus.toast(f"Bambu Cloud: {n} baskı geçmişe eklendi / tamamlandı, gramaj makaralardan düşüldü.", "success")

    def sync_from_cloud(self, limit: int = CLOUD_SYNC_LIMIT, automatic: bool = False) -> dict:
        """Bambu Cloud görev listesindeki bitmiş / iptal edilmiş baskılardan kaydı olmayanları ekler.

        * Yalnızca takip başladıktan sonraki görevler (eski bulut geçmişi güncel makaralardan düşülmez)
        * Mükerrer kontrol: bulut görev kimliği, zaman aralığı çakışması, ad + başlangıç (silinenler dahil)
        * Kayıtlı ama verisi eksik baskı (görsel / gramaj yok) tamamlanır; canlı bağlantı yokken
          'yazdırılıyor' kalmış kayıt bulut durumuna göre kapatılır.
        """
        if self.mode != "real":
            return {"imported": [], "updated": [], "closed": [], "skipped": 0, "error": True,
                    "message": "Simülasyon modunda Bambu Cloud senkronizasyonu yapılmaz."}
        eff = self.settings()
        if not eff.has_cloud:
            msg = "Bambu Cloud oturumunun süresi dolmuş; yeniden giriş yapın." if eff.cloud_expired else "Bambu Cloud hesabına giriş yapılmamış."
            return {"imported": [], "updated": [], "closed": [], "skipped": 0, "message": msg, "error": True}
        try:
            tasks = bambu_cloud.fetch_tasks(eff.cloud_token, eff.printer_serial, limit)
        except bambu_cloud.CloudError as exc:
            self.last_cloud_message = str(exc)
            return {"imported": [], "updated": [], "closed": [], "skipped": 0, "message": str(exc), "error": True}
        imported: List[int] = []
        updated: List[int] = []
        closed: List[int] = []
        skipped = 0
        live = self.mqtt is not None and self.mqtt.connected  # canlı rapor geliyorsa bitişi takipçi görür
        with self._cloud_lock:
            with session_scope(self.session_factory) as s:
                since = print_history.auto_sync_since(s)
            for task in sorted(tasks, key=lambda t: t.start or bambu_cloud.UTC_MIN):
                if not task.is_done or task.start is None:
                    continue  # sürüyor: MQTT ile izlenir, bitince eklenir
                if task.start < since - print_history.START_SLACK:
                    continue  # takip başlamadan önceki baskı
                try:
                    outcome, job_id = self._apply_cloud_task(task, live)
                except Exception:
                    log.exception("Bulut görevi işlenemedi: %s", task.id)
                    continue
                if outcome == "imported":
                    imported.append(job_id)
                elif outcome == "updated":
                    updated.append(job_id)
                elif outcome == "closed":
                    closed.append(job_id)
                else:
                    skipped += 1
        self.last_cloud_sync = utcnow()
        if imported or updated or closed:
            self.bus.publish("jobs_changed")
            self.bus.publish("spools_changed")
            self.publish_status(force=True)
        msg = f"Bambu Cloud: {len(imported)} yeni baskı eklendi"
        if updated:
            msg += f", {len(updated)} kaydın eksikleri tamamlandı"
        if closed:
            msg += f", {len(closed)} süren kayıt kapatıldı"
        msg += f", {skipped} görev zaten kayıtlı."
        self.last_cloud_message = msg
        return {"imported": imported, "updated": updated, "closed": closed, "skipped": skipped, "message": msg}

    def _apply_cloud_task(self, task: "bambu_cloud.CloudTask", live: bool):
        """Tek bir bitmiş bulut görevini işler: (sonuç, iş ID'si). Sonuç: imported|updated|closed|skipped."""
        with session_scope(self.session_factory) as s:
            records = print_history.recorded_prints(s, include_deleted=True)
        match = print_history.find_cloud_record(records, task.id, task.title, task.start, task.end)
        dual_ext = job_service.dual_external(self.state)
        mapping = [job_service.tray_key(v, True, dual_ext) for v in bambu_cloud.task_tray_mapping(task)]
        if match is not None and match.job_id is None:
            return "skipped", None  # kullanıcı silmiş: geri getirme, yeniden düşme
        if match is not None:
            return self._enrich_from_cloud(match.job_id, task, mapping, live)
        cover = bambu_cloud.download_cover(task.cover)
        parsed = bambu_cloud.task_to_project(task, cover)
        with self.tracker._lock, session_scope(self.session_factory) as s:
            # İndirme sürerken MQTT / başka senkronizasyon aynı baskıyı kaydetmiş olabilir
            again = print_history.find_cloud_record(print_history.recorded_prints(s, include_deleted=True),
                                                    task.id, task.title, task.start, task.end)
            if again is not None:
                return "skipped", again.job_id
            job = job_service.import_parsed_as_finished(
                s, parsed, "cloud", self.config.thumbnails_dir, settings_service.effective(s, self.config),
                file_name=parsed.source_name, started_at=task.start, finished_at=task.end,
                status="finished" if task.is_finished else "failed", progress=task.progress,
                ams_mapping=mapping,
            )
            job.cloud_task_id = task.id
            job.printer_task = task.title
            job.notes = CLOUD_SYNC_NOTE
            log.info("Bulut görevi geçmişe eklendi: #%s %s (%s g)", job.id, task.title, task.weight_g)
            return "imported", job.id

    def _enrich_from_cloud(self, job_id: int, task: "bambu_cloud.CloudTask", mapping, live: bool):
        with session_scope(self.session_factory) as s:
            job = s.get(PrintJob, job_id)
            if job is None or job.is_sample:
                return "skipped", job_id
            running = job.status == "running"
            missing_grams = not any(u.planned_g or u.deducted_g for u in job.filaments)
            missing_thumb = not job.thumbnail
        if running and live:
            return "skipped", job_id  # yazıcıdan canlı rapor geliyor: bitişi takipçi kaydeder
        if not (running or missing_grams or missing_thumb):
            with session_scope(self.session_factory) as s:
                job = s.get(PrintJob, job_id)
                if job is not None and not job.cloud_task_id:
                    job.cloud_task_id = task.id
            return "skipped", job_id
        cover = bambu_cloud.download_cover(task.cover) if (missing_thumb or missing_grams) else None
        parsed = bambu_cloud.task_to_project(task, cover)
        with self.tracker._lock, session_scope(self.session_factory) as s:
            job = s.get(PrintJob, job_id)
            if job is None:
                return "skipped", job_id
            if not job.cloud_task_id:
                job.cloud_task_id = task.id
            if missing_grams or missing_thumb:
                # Takipçi bu kaydı açarken SD kart / FTPS verisi alınamamıştı: buluttaki veriyle tamamla
                job_service.attach_project(s, job, parsed, self.config.thumbnails_dir,
                                           settings_service.effective(s, self.config), ams_mapping=mapping)
        if running:
            end = task.end or utcnow()
            self.tracker.finalize_from_cloud(job_id, task.is_finished, task.progress, end, CLOUD_END_NOTE)
            log.info("Süren kayıt bulut durumuna göre kapatıldı: #%s (%s)", job_id, "bitti" if task.is_finished else "iptal")
            return "closed", job_id
        return ("updated", job_id) if (missing_grams or missing_thumb) else ("skipped", job_id)

    # ---------------------------------------------------------------- FTPS senkronizasyonu

    def sync_from_printer(self, limit: int = 10) -> dict:
        """Yazıcıdaki .3mf dosyalarından henüz kaydı olmayanları içe aktarır."""
        if self.mode == "simulation":
            spec = [FilamentSpec(type="PLA", color="#000000", used_g=23.4)]
            name = "FTPS Örnek - " + PROJECT_NAMES[int(time.time()) % len(PROJECT_NAMES)]
            blob = build_3mf(name, spec, prediction_s=2700)
            parsed = parse_3mf(blob, source_name=f"/cache/{name}.gcode.3mf")
            with session_scope(self.session_factory) as s:
                eff = settings_service.effective(s, self.config)
                job = job_service.import_parsed_as_finished(
                    s, parsed, "ftps", self.config.thumbnails_dir, eff, file_name=parsed.source_name
                )
                job.source = "simulation"
                ids = [job.id]
            self.bus.publish("jobs_changed")
            self.bus.publish("spools_changed")
            return {
                "imported": ids,
                "skipped": 0,
                "message": "Simülasyon: yazıcıda bulunan 1 örnek dosya içe aktarıldı.",
            }

        with self._sync_lock:
            return self._sync_files(limit, automatic=False)

    def _sync_files(self, limit: int, automatic: bool) -> dict:
        """`_sync_lock` altında çağrılır. Kayıt kontrolü dosya adı + mtime ikilisiyle yapılır."""
        eff = self.settings()
        imported: List[int] = []
        skipped = 0
        errors: List[str] = []
        try:
            with self._ftps(eff) as ftp:
                files = ftp.list_3mf()
                current = self._printing_file(files)
                with session_scope(self.session_factory) as s:
                    known = print_history.recorded_prints(s, include_deleted=automatic)
                    since = print_history.auto_sync_since(s) if automatic else None
                pending = []
                for f in files:
                    if since is not None and (f.modified is None or as_utc(f.modified) < since):
                        continue  # takip başlamadan önceki dosya: yalnızca elle senkronizasyonda
                    if f is current or print_history.is_file_recorded(known, f):
                        skipped += 1
                        continue
                    pending.append(f)
                for f in pending[:limit]:
                    try:
                        parsed = parse_3mf(ftp.download(f.path), source_name=f.path)
                    except ThreeMFError as exc:
                        errors.append(f"{f.name}: {exc}")
                        continue
                    started = as_utc(f.modified)
                    if started and started + timedelta(seconds=parsed.prediction_s or 0) > utcnow():
                        skipped += 1  # yeni gönderilmiş, henüz bitmiş olamaz
                        continue
                    with self.tracker._lock, session_scope(self.session_factory) as s:
                        # İndirme sürerken MQTT aynı baskıyı kaydetmiş olabilir.
                        if print_history.is_file_recorded(print_history.recorded_prints(s, automatic), f):
                            skipped += 1
                            continue
                        job = job_service.import_parsed_as_finished(
                            s,
                            parsed,
                            "ftps",
                            self.config.thumbnails_dir,
                            settings_service.effective(s, self.config),
                            file_name=f.path,
                            started_at=started,
                            file_mtime=started,
                        )
                        imported.append(job.id)
        except Exception as exc:
            return {"imported": imported, "skipped": skipped, "message": describe_error(exc), "error": True}
        finally:
            if imported:
                self.bus.publish("jobs_changed")
                self.bus.publish("spools_changed")
        msg = f"{len(imported)} yeni baskı içe aktarıldı, {skipped} dosya zaten kayıtlı."
        if errors:
            msg += " Hatalar: " + "; ".join(errors[:3])
        return {"imported": imported, "skipped": skipped, "message": msg}

    def _printing_file(self, files: List[RemoteFile]) -> Optional[RemoteFile]:
        """Şu an basılan dosya (bitmiş baskı olarak içe aktarılmamalı)."""
        with self._lock:
            st = dict(self.state)
        if (st.get("gcode_state") or "").upper() not in ("PREPARE", "SLICING", "RUNNING", "PAUSE"):
            return None
        return select_active_3mf(files, st.get("subtask_name") or "", st.get("gcode_file") or "")

    # ---------------------------------------------------------------- otomatik senkronizasyon

    def request_auto_sync(self) -> None:
        """Açılışta ve her MQTT bağlantısında çağrılır; arka planda tek thread çalışır."""
        if self.mode != "real":
            return
        with self._auto_lock:
            self._auto_requested = True
            if self._auto_running:
                return
            self._auto_running = True
        threading.Thread(target=self._auto_sync_loop, daemon=True, name="auto-sync").start()

    def _auto_sync_loop(self) -> None:
        while True:
            with self._auto_lock:
                if not self._auto_requested or self._stopping.is_set():
                    self._auto_running = False
                    return
                self._auto_requested = False
            # Yazıcının şu an ne bastığı bilinsin diye ilk raporu bekle (gelmezse yine de dene).
            self._first_report.wait(FIRST_REPORT_WAIT_S)
            if self._stopping.is_set() or self.mode != "real":
                continue
            if self.link == LINK_CLOUD:
                self._cloud_wake.set()  # ev ağı dışında: FTPS yerine Bambu Cloud
                continue
            if self._auto_ok_at is not None and time.monotonic() - self._auto_ok_at < AUTO_SYNC_MIN_INTERVAL_S:
                continue
            try:
                with self._sync_lock:
                    result = self._sync_files(AUTO_SYNC_LIMIT, automatic=True)
            except Exception:
                log.exception("Otomatik FTPS senkronizasyonu hatası")
                continue
            log.info("Otomatik FTPS senkronizasyonu: %s", result["message"])
            if not result.get("error"):
                self._auto_ok_at = time.monotonic()
            if result["imported"]:
                self.bus.toast(f"Uygulama kapalıyken yapılan {len(result['imported'])} baskı geçmişe eklendi.", "success")

    # ---------------------------------------------------------------- bitişi kaçırılan baskı

    def _check_missed_finish(self, data: dict) -> None:
        """Yazıcı FINISH gösteriyor: bu baskı hiç kaydedilmemişse (uygulama kapalıydı) geçmişe ekle."""
        if self.mode != "real" or self.tracker.active_job_id is not None:
            return
        if (data.get("gcode_state") or "").upper() != TERMINAL_OK:
            return
        key = (print_id(data), (data.get("subtask_name") or "").strip())
        if not key[1] or key == self._finish_checked:
            return
        self._finish_checked = key
        threading.Thread(target=self._recover_finished, args=(dict(data),), daemon=True, name="recover").start()

    def _recover_finished(self, data: dict) -> Optional[int]:
        try:
            with self._sync_lock:
                job_id = self._recover_locked(data)
        except Exception:
            log.exception("Kaçırılan baskı kurtarılamadı")
            self._finish_checked = None  # sonraki raporda yeniden dene
            return None
        if job_id is not None:
            self.bus.toast("Uygulama kapalıyken biten son baskı geçmişe eklendi.", "success")
            self.bus.publish("jobs_changed")
            self.bus.publish("spools_changed")
            self.publish_status(force=True)
        return job_id

    def _recover_locked(self, data: dict) -> Optional[int]:
        current, name = print_id(data), (data.get("subtask_name") or "").strip()
        gcode_file = data.get("gcode_file") or ""
        plate = active_plate_index(gcode_file, name)
        with session_scope(self.session_factory) as s:
            records = print_history.recorded_prints(s, include_deleted=True)
        if current and any(r.printer_job_id == current for r in records):
            return None

        now = utcnow()
        parsed = self._read_studio_package(name, plate, now)
        remote: Optional[RemoteFile] = None
        if parsed is None:
            parsed, remote = self._read_remote_file(name, gcode_file, plate)
        sent_at = parsed.sent_at if parsed else None

        for r in records:
            if r.printer_job_id and current:
                continue  # başka kimlikli baskı: aynı dosyanın önceki basımı
            if remote is not None or sent_at is None:
                same = r.covers(remote.name if remote else name, remote.modified if remote else None)
            else:
                same = r.covers(name, sent_at)
            if same:
                if current and r.job_id is not None:
                    with session_scope(self.session_factory) as s:
                        s.get(PrintJob, r.job_id).printer_job_id = current
                return None
        if not current:
            # Kimliksiz baskı yalnızca takip penceresindeki bir dosyayla kanıtlanabiliyorsa eklenir.
            with session_scope(self.session_factory) as s:
                if sent_at is None or sent_at < print_history.auto_sync_since(s):
                    return None
        elif parsed is None and not any(r.source == "printer" for r in records):
            return None  # ilk kurulum: yazıcıdaki eski bitiş sinyali, "kaçırılmış" baskı değil

        # Dosya zamanı başka bir basıma aitse (aynı dosya yeniden basılmış) başlangıç bilinmiyor demektir.
        claimed = sent_at is not None and any(
            r.started_at is not None and abs(r.started_at - sent_at) <= print_history.START_SLACK for r in records
        )
        started = None if claimed else sent_at
        if parsed is None:
            parsed = ParsedProject(name=name, plate_index=plate or 1, prediction_s=0, weight_g=0.0, source_name=gcode_file)
        with self.tracker._lock, session_scope(self.session_factory) as s:
            job = job_service.import_parsed_as_finished(
                s, parsed, "printer", self.config.thumbnails_dir, settings_service.effective(s, self.config),
                file_name=remote.path if remote else gcode_file,
                started_at=started,
                file_mtime=remote.modified if remote else None,
            )
            job.name = name
            job.printer_task = name
            job.printer_job_id = current
            job.notes = MISSED_END_NOTE if started else (
                "Uygulama kapalıyken basıldı; gerçek bitiş saati bilinmiyor, algılandığı an yazıldı."
            )
            log.info("Kaçırılan baskı eklendi: #%s %s", job.id, name)
            return job.id

    def _read_studio_package(self, name: str, plate: Optional[int], before: datetime) -> Optional[ParsedProject]:
        try:
            path = find_sent_package(name, plate, before)
            if path is None:
                return None
            sent_at = package_time(path)
            parsed = parse_3mf(path, plate_index=plate, source_name=name)
        except Exception as exc:
            log.warning("Bambu Studio paketi okunamadı, FTPS denenecek: %s", exc)
            return None
        parsed.sent_at = sent_at
        log.info("3MF Bambu Studio paketinden alındı: plaka %s, %s g", parsed.plate_index, parsed.weight_g)
        return parsed

    def _read_remote_file(self, name: str, gcode_file: str, plate: Optional[int]):
        """Yazıcının SD kartındaki dosya: (ParsedProject, RemoteFile) ya da (None, None)."""
        eff = self.settings()
        with self._ftps(eff) as ftp:
            f = select_active_3mf(ftp.list_3mf(), name, gcode_file)
            if f is None:
                return None, None
            parsed = parse_3mf(ftp.download(f.path), plate_index=plate, source_name=f.path)
        parsed.sent_at = parsed.file_mtime = as_utc(f.modified)
        return parsed, f

    # ---------------------------------------------------------------- teşhis

    def debug_info(self, ftps_limit: int = 10) -> dict:
        """Son MQTT alanları + tracker durumu + FTPS'teki en yeni dosyalar (hızlı teşhis)."""
        with self._lock:
            st = copy.deepcopy(self.state)
        ams = st.get("ams") or {}
        tracker = self.tracker
        info = {
            "mode": self.mode,
            "connection": self.connection,
            "link": self.link,
            "cloud": {"last_sync": iso_utc(self.last_cloud_sync), "message": self.last_cloud_message},
            "last_update": iso_utc(self.last_update),
            "mqtt": {
                "subtask_name": st.get("subtask_name"),
                "print_id": print_id(st),
                "gcode_file": st.get("gcode_file"),
                "gcode_state": st.get("gcode_state"),
                "mc_percent": st.get("mc_percent"),
                "layer_num": st.get("layer_num"),
                "tray_now": ams.get("tray_now"),
                "ams_mapping": st.get("ams_mapping"),
                "ams_mapping2": st.get("ams_mapping2"),
                "vt_tray": st.get("vt_tray"),
                # Çift nozullu yazıcıda (X2D/H2D) harici makaralar: id 254 / 255
                "vir_slot": st.get("vir_slot"),
                "plate_index": active_plate_index(st.get("gcode_file"), st.get("subtask_name")),
            },
            "last_project_file": self.last_project_file or None,
            "tracker": {
                "armed": tracker.armed,
                "active_job_id": tracker.active_job_id,
                "task_key": tracker.task_key,
                "last_percent": tracker.last_percent,
                "trays_used": [list(t) for t in tracker.trays_used],
                "ams_mapping": [list(t) if t else None for t in tracker.ams_mapping],
            },
        }
        with session_scope(self.session_factory) as s:
            recent = s.query(PrintJob).order_by(PrintJob.started_at.desc()).limit(5).all()
            info["recent_jobs"] = [
                {"id": j.id, "name": j.name, "printer_job_id": j.printer_job_id, "status": j.status,
                 "started_at": iso_utc(j.started_at), "finished_at": iso_utc(j.finished_at), "duration_s": j.duration_s}
                for j in recent
            ]
        if self.mode != "real":
            info["ftps"] = {"ok": False, "message": "Simülasyon modunda FTPS kullanılmıyor.", "files": []}
            return info
        if self.link == LINK_CLOUD:
            info["ftps"] = {"ok": False, "message": "Bambu Cloud modunda (ev ağı dışında) FTPS kullanılamaz.", "files": []}
            return info
        eff = self.settings()
        with session_scope(self.session_factory) as s:
            records = print_history.recorded_prints(s)
        try:
            with self._ftps(eff) as ftp:
                files = ftp.list_3mf()
                match = select_active_3mf(files, st.get("subtask_name") or "", st.get("gcode_file") or "")
            info["ftps"] = {
                "ok": True,
                "total_3mf": len(files),
                "files": [
                    {"path": f.path, "modified": iso_utc(f.modified), "size": f.size,
                     "recorded": print_history.is_file_recorded(records, f)}
                    for f in files[:ftps_limit]
                ],
                "active_match": match.path if match else None,
            }
        except Exception as exc:
            info["ftps"] = {"ok": False, "message": describe_error(exc), "files": []}
        return info

    # ---------------------------------------------------------------- anlık durum

    def publish_status(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_status_publish < 0.4:
            return
        self._last_status_publish = now
        try:
            self.bus.publish("status", self.snapshot())
        except Exception:  # pragma: no cover
            log.exception("Durum yayınlanamadı")

    def ams_view(self, s) -> dict:
        slots = s.query(AmsSlot).order_by(AmsSlot.ams_id, AmsSlot.tray_id).all()
        spool_ids = {c["spool_id"] for sl in slots for c in sl.candidates}
        spools = {sp.id: sp for sp in s.query(Spool).filter(Spool.id.in_(spool_ids)).all()} if spool_ids else {}
        tray_now = str(self.state.get("ams", {}).get("tray_now", ""))
        units_meta = {str(u.get("id")): u for u in (self.state.get("ams", {}).get("ams") or [])}
        units_known = isinstance(self.state.get("ams", {}).get("ams"), list)
        running = (self.state.get("gcode_state") or "").upper() == "RUNNING"
        # Yüklü tepsi: tray_now, çift nozulda gerekirse aktif ekstruderin `snow` alanı (AMS HT 128+ dahil)
        loaded = job_service.loaded_tray(self.state) if self.state else None
        dual = self._is_dual() and job_service.dual_external(self.state)
        # Bu baskıda kullanılan slotlar: yazıcının ams_mapping'i + şimdiye kadar aktif olan tepsiler
        in_print = {k for k in self.tracker.ams_mapping if k} | set(self.tracker.trays_used)
        units: dict = {}
        externals: list = []
        for sl in slots:
            active = loaded == (sl.ams_id, sl.tray_id)
            if sl.ams_id == ams_service.EXTERNAL_AMS_ID:
                active = active and running
            item = {
                "ams_id": sl.ams_id,
                "tray_id": sl.tray_id,
                "key": sl.key,
                "label": sl.label,
                "tray_type": sl.tray_type,
                "tray_color": sl.tray_color,
                "match_status": sl.match_status,
                "spool": spool_brief(sl.spool),
                "candidates": [
                    {"distance": c["distance"], **(spool_brief(spools.get(c["spool_id"])) or {"id": c["spool_id"]})}
                    for c in sl.candidates
                    if c["spool_id"] in spools
                ],
                "active": active,
                "in_print": (sl.ams_id, sl.tray_id) in in_print,
                "is_external": sl.ams_id == ams_service.EXTERNAL_AMS_ID,
            }
            if sl.ams_id == ams_service.EXTERNAL_AMS_ID:
                # Çift nozul: vir_slot 254 (uygulamada tepsi 0) sol, 255 (tepsi 1) sağ/ana nozulu besler
                item["nozzle"] = ("left" if sl.tray_id == 0 else "right") if dual else ""
                externals.append(item)
                continue
            if units_known and str(sl.ams_id) not in units_meta:
                continue  # sökülmüş ünite: slot kaydı kalır (geri takılınca bağlantılar döner) ama gösterilmez
            unit = units.setdefault(
                sl.ams_id,
                {
                    "id": sl.ams_id,
                    "name": printer_models.ams_unit_name(sl.ams_id),
                    "type": self._ams_type(sl.ams_id, units_meta.get(str(sl.ams_id))),
                    # Çift nozulda ünitenin beslediği nozul: right | left | both (Track Switch) | ""
                    "nozzle": self._ams_nozzle(units_meta.get(str(sl.ams_id))),
                    "humidity": units_meta.get(str(sl.ams_id), {}).get("humidity"),
                    "temp": units_meta.get(str(sl.ams_id), {}).get("temp"),
                    "slots": [],
                },
            )
            unit["slots"].append(item)
        if not externals:
            # Yazıcı henüz vt_tray göndermedi: kart yine görünsün, makara bağlanabilsin.
            externals.append({
                "ams_id": ams_service.EXTERNAL_AMS_ID, "tray_id": 0, "key": "255-0", "label": "Harici",
                "tray_type": "", "tray_color": "", "match_status": "empty", "spool": None, "candidates": [],
                "active": False, "in_print": (ams_service.EXTERNAL_AMS_ID, 0) in in_print, "is_external": True,
                "nozzle": "",
            })
        return {"units": list(units.values()), "external": externals[0], "externals": externals, "tray_now": tray_now}

    def _ams_type(self, ams_id: int, meta: Optional[dict] = None) -> str:
        if ams_id in self.ams_types:
            return self.ams_types[ams_id]
        kind = printer_models.ams_info((meta or {}).get("info"))[0]
        if kind:
            return kind
        if ams_id >= printer_models.AMS_HT_BASE:
            return printer_models.AMS_HT
        return ""

    def _is_dual(self) -> bool:
        model = self.model.model
        return (model.dual_nozzle if model is not None else False) or job_service.dual_external(self.state)

    def _ams_nozzle(self, meta: Optional[dict]) -> str:
        """Yalnızca çift nozullu yazıcıda anlamlıdır; tek nozulda boş döner."""
        return printer_models.ams_info((meta or {}).get("info"))[1] if self._is_dual() else ""

    def snapshot(self) -> dict:
        st = self.state
        with session_scope(self.session_factory) as s:
            ams = self.ams_view(s)
            active = None
            if self.tracker.active_job_id:
                job = s.get(PrintJob, self.tracker.active_job_id)
                if job is not None:
                    pct = max(0.0, min(100.0, float(job.progress or 0.0)))
                    active = {
                        "id": job.id,
                        "name": job.name,
                        "thumbnail_url": job.thumbnail_url,
                        "estimated_s": job.estimated_s,
                        "started_at": iso_utc(job.started_at),
                        "total_planned_g": round(sum(f.planned_g for f in job.filaments), 2),
                        "filaments": [
                            {
                                "id": f.id,
                                "filament_index": f.filament_index,
                                "material": f.material,
                                "color_hex": f.color_hex,
                                "color_name": f.color_name,
                                "planned_g": f.planned_g,
                                # tahmini: ilerleme yüzdesiyle orantılı (gerçek düşüm baskı bitince)
                                "consumed_g": round(f.planned_g * pct / 100.0, 2),
                                "spool_label": f.spool_label,
                                "spool_id": f.spool_id,
                                "ams_slot": f.ams_slot,
                                "match_source": f.match_source,
                                "is_external": f.is_external,
                            }
                            for f in job.filaments
                        ],
                    }
            unassigned = s.query(PrintJob).filter(PrintJob.needs_assignment.is_(True)).count()
        model = self.model.model
        nozzles = printer_models.nozzles(st, model) if st else []
        if nozzles and len(nozzles) == 1 and st.get("nozzle_temper") is None:
            nozzles = []
        bed = printer_models.bed_temps(st) if st else (None, None)
        # Kabin sensörü yoksa (A1, P1P, P1S) kart gizlenir; model bilinmiyorsa veri geldiyse gösterilir
        has_chamber = model.chamber_temp if model is not None and model.known else bool(
            st and printer_models.chamber_temp(st))
        return {
            "mode": self.mode,
            "connection": self.connection,
            "connection_detail": self.connection_detail,
            "link": self.link,  # lan | cloud | ""
            "gcode_state": st.get("gcode_state", "UNKNOWN") if st else "UNKNOWN",
            "percent": st.get("mc_percent", 0),
            "remaining_min": st.get("mc_remaining_time", 0),
            "layer": st.get("layer_num", 0),
            "total_layers": st.get("total_layer_num", 0),
            "nozzle": st.get("nozzle_temper"),
            "nozzle_target": st.get("nozzle_target_temper"),
            "nozzles": nozzles,
            "bed": bed[0],
            "bed_target": bed[1],
            "chamber": printer_models.chamber_temp(st) if has_chamber else None,
            "has_chamber": has_chamber,
            "model": self.model.as_dict(),
            "subtask_name": st.get("subtask_name", ""),
            "wifi_signal": st.get("wifi_signal", ""),
            "speed_level": st.get("spd_lvl"),
            "print_error": st.get("print_error", 0),
            "active_job": active,
            "ams": ams,
            "unassigned_count": unassigned,
            "last_update": iso_utc(self.last_update),
            "simulation_printing": bool(self.simulator and self.simulator.busy),
        }
