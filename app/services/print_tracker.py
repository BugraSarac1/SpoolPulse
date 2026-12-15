"""Baskı durum makinesi.

Bambu yazıcılar yeni bir baskının başında (veya bağlantı kurulur kurulmaz) bir önceki
baskının `FINISH` durumunu tekrar yayınlayabilir. Bu yüzden bir baskı, **ancak bu
oturumda önce `RUNNING` görüldükten sonra** gelen `FINISH` / `FAILED` ile kesinleşir.

Durumlar:  IDLE ─► PREPARE ─► RUNNING ⇄ PAUSE ─► FINISH | FAILED
                                     (silah)        (kesinleştir)

Aynı dosya tekrar basılabildiği için baskılar ada göre değil, yazıcının her baskıya verdiği
`subtask_id` ile ayırt edilir. Uygulama kapalıyken (veya bilgisayar uykudayken) biten baskının
bitişi "şu an" değil, en son bilinen kalan süreye göre hesaplanan andır.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta
from typing import Callable, List, Optional

from sqlalchemy.orm import Session, sessionmaker

from app.config import AppConfig
from app.database import session_scope
from app.models import AmsSlot, PrintJob, utcnow
from app.services.matcher import color_distance, normalize_material
from app.services import jobs as job_service
from app.services import settings_service
from app.services.jobs import TrayKey
from app.services.threemf_parser import active_plate_index
from app.timeutil import as_utc

log = logging.getLogger(__name__)

ACTIVE_STATES = {"RUNNING", "PAUSE"}
TERMINAL_OK = "FINISH"
TERMINAL_FAIL = "FAILED"
# Sonu kaçırılan (yazıcı IDLE'a dönmüş / başka baskıya geçmiş) bir baskı bu yüzdeye
# ulaşmışsa tamamlanmış sayılır: Bambu FINISH'ten hemen önce %98-99'da kalabiliyor.
ASSUME_COMPLETE_PCT = 95.0
# Bu kadar süre rapor gelmediyse arada olanlar "görülmemiş" sayılır (baskı sırasında rapor sürekli akar).
OBSERVATION_GAP = timedelta(minutes=5)
# Yeni başlayan baskıda ilk raporlar önceki baskının kimliğini / yüzdesini taşıyabilir.
SETTLE_TIME = timedelta(minutes=2)
MISSED_END_NOTE = "Bitişi görülmedi (uygulama kapalıydı); bitiş saati tahmini süreye göre hesaplandı."
# Elektrik kesintisi: yazıcı açılınca kısa süre IDLE/FAILED bildirip ardından baskıya devam edebilir
# (Power Loss Recovery). Bu süre içinde aynı baskı aynı yüzdeden sürerse kayıt yeniden açılır.
RESUME_WINDOW = timedelta(hours=24)
RESUME_TOLERANCE_PCT = 5.0
RESUMED_NOTE = "Kesinti sonrası (ör. elektrik) yazıcı baskıya devam etti; kayıt yeniden açıldı."


def _keys_to_json(keys) -> str:
    return json.dumps([list(k) if k else None for k in keys])


def _keys_from_json(text: str) -> list:
    try:
        raw = json.loads(text or "[]")
    except ValueError:
        return []
    return [tuple(k) if isinstance(k, list) and len(k) == 2 else None for k in raw]


def _has_ams(data: dict) -> bool:
    return bool(((data.get("ams") or {}).get("ams")) or [])


def _ams_mapping(data: dict) -> List[Optional[TrayKey]]:
    """`.3mf` filament sırası -> fiziksel slot. `ams_mapping[i]` = (i+1). filamentin slotu.

    Eski biçim: [0, 1, 2, 3, 254] (0-15 AMS slotu, 254 harici makara, -1/255 eşlenmemiş).
    Yeni biçim (`ams_mapping2`, çift nozul): [{"ams_id": 0, "slot_id": 1}, {"ams_id": 254, "slot_id": 0}].
    İkisi birden varsa her filament için `ams_mapping2` önceliklidir.
    """
    has_ams = _has_ams(data)
    dual_ext = job_service.dual_external(data)
    raw1 = data.get("ams_mapping")
    raw2 = data.get("ams_mapping2")
    m1 = [job_service.tray_key(v, has_ams, dual_ext) for v in raw1] if isinstance(raw1, list) else []
    m2 = [job_service.tray_key(v, has_ams, dual_ext) for v in raw2] if isinstance(raw2, list) else []
    size = max(len(m1), len(m2))
    return [
        (m2[i] if i < len(m2) and m2[i] is not None else (m1[i] if i < len(m1) else None))
        for i in range(size)
    ]


def _active_tray(data: dict) -> Optional[TrayKey]:
    """Şu an gerçekten baskı yapan slot. Isınma/kalibrasyon (katman 0) sırasındaki değer yok sayılır."""
    layer = data.get("layer_num")
    try:
        printing = int(layer) >= 1 if layer is not None else float(data.get("mc_percent") or 0) > 0
    except (TypeError, ValueError):
        printing = False
    if not printing:
        return None
    return job_service.loaded_tray(data)


def _task_key(print_data: dict) -> str:
    return (print_data.get("subtask_name") or print_data.get("gcode_file") or "").strip()


def print_id(data: dict) -> str:
    """Yazıcının bu baskıya verdiği benzersiz kimlik; yoksa boş ('0' = kimliksiz yerel baskı)."""
    for field in ("subtask_id", "job_id"):
        value = str(data.get(field) or "").strip()
        if value not in ("", "0", "-1"):
            return value
    return ""


def _number(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _elapsed(data: dict) -> timedelta:
    """Yüzde ve kalan süreden, baskının ne kadardır sürdüğü."""
    pct = _number(data.get("mc_percent"))
    remaining = max(0.0, _number(data.get("mc_remaining_time")))
    if not 0 < pct < 100:
        return timedelta(0)
    return timedelta(minutes=remaining * pct / (100.0 - pct))


class PrintTracker:
    def __init__(
        self,
        session_factory: sessionmaker,
        config: AppConfig,
        source_provider: Callable[[], str] = lambda: "printer",
        on_job_started: Optional[Callable[[int, dict], None]] = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.session_factory = session_factory
        self.config = config
        self.source_provider = source_provider
        self.on_job_started = on_job_started
        self.clock = clock
        self._lock = threading.RLock()
        self.armed = False
        self.active_job_id: Optional[int] = None
        self.task_key = ""
        self.last_percent = 0.0
        self.last_state = ""
        self.print_id = ""
        self._observed_at: Optional[datetime] = None  # son raporun geldiği an
        self.trays_used: List[TrayKey] = []
        self.ams_mapping: List[Optional[TrayKey]] = []
        self.last_finalized_job_id: Optional[int] = None
        self.last_remaining = 0.0
        self.current_tray: Optional[TrayKey] = None  # şu an baskı yapan slot (Auto-Refill takibi)
        self.last_refill: Optional[dict] = None  # son kaydedilen geçiş (bildirim için)
        self._restore()

    # -------------------------------------------------------------- yardımcılar

    def _restore(self) -> None:
        """Uygulama yeniden başlarsa yarım kalan `running` işi sahiplen."""
        with session_scope(self.session_factory) as s:
            job = (
                s.query(PrintJob)
                .filter(PrintJob.status == "running")
                .order_by(PrintJob.started_at.desc())
                .first()
            )
            if job is not None:
                self.armed = True
                self.active_job_id = job.id
                self.task_key = job.printer_task
                self.print_id = job.printer_job_id or ""
                self._observed_at = None
                self.last_percent = job.progress or 0.0
                # Uygulama kapanıp açıldı: yazıcının eşlemesi ve kullanılan tepsiler kaybolmasın
                self.ams_mapping = _keys_from_json(job.ams_mapping_json)
                self.trays_used = [k for k in _keys_from_json(job.trays_used_json) if k]
                self.current_tray = self.trays_used[-1] if self.trays_used else None

    def reset(self) -> None:
        with self._lock:
            self.armed = False
            self.active_job_id = None
            self.task_key = ""
            self.last_percent = 0.0
            self.last_state = ""
            self.print_id = ""
            self._observed_at = None
            self.trays_used = []
            self.ams_mapping = []
            self.current_tray = None

    def _settings(self, s: Session):
        return settings_service.effective(s, self.config)

    # -------------------------------------------------------------- ana giriş

    def process(self, print_data: dict) -> List[str]:
        """Birleştirilmiş `print` raporunu işler. Oluşan olay adlarını döndürür."""
        with self._lock:
            return self._process(print_data)

    def _process(self, data: dict) -> List[str]:
        events: List[str] = []
        state = (data.get("gcode_state") or "").upper()
        if not state:
            return events
        percent = data.get("mc_percent")
        key = _task_key(data)
        now = as_utc(self.clock())
        gap = self._observed_at is None or now - self._observed_at > OBSERVATION_GAP
        self._observed_at = now

        if self.armed and state in ACTIVE_STATES | {"PREPARE", TERMINAL_OK, TERMINAL_FAIL}:
            if self._is_other_print(data, state, now, gap):
                # Önceki baskının sonunu kaçırdık (yazıcı başka baskıya geçmiş).
                started = now - _elapsed(data) if state in ACTIVE_STATES else now
                events.append(self._finalize_missed(gap, started))
            else:
                self._adopt_print_id(print_id(data))

        if state in ACTIVE_STATES:
            if not self.armed and state == "RUNNING":
                events.append(self._start_job(data, late=gap))
            if self.armed and percent is not None:
                try:
                    pct = float(percent)
                except (TypeError, ValueError):
                    pct = self.last_percent
                if state == "PAUSE" and pct < self.last_percent:
                    # Yazıcı yeniden açılırken (kurtarma ekranı) %0 bildirebilir: ilerleme geri gitmez.
                    pct = self.last_percent
                remaining = data.get("mc_remaining_time") if state == "RUNNING" else None
                remaining_changed = _number(remaining) > 0 and _number(remaining) != self.last_remaining
                if pct != self.last_percent or remaining_changed:
                    # Kesintiden sonra yüzde aynı kalsa da kalan süre (beklenen bitiş) yenilenir.
                    if remaining_changed:
                        self.last_remaining = _number(remaining)
                    if pct != self.last_percent:
                        events.append("job_progress")
                    self.last_percent = pct
                    self._update_progress(pct, now, remaining)
            self.last_refill = None
            if self.armed and self._observe_ams(data, state):
                self.bind_ams()
                events.append("job_ams_bound")
            if self.last_refill:
                events.append("job_refill")

        elif state == TERMINAL_OK:
            if self.armed:
                # FINISH: mc_percent 98/99'da kalsa bile %100 tamamlandı ve tam gramaj.
                self._finalize(TERMINAL_OK, self._end_time(gap, now))
                events.append("job_finished")
            elif self.last_state != state:
                log.info("RUNNING görülmeden gelen FINISH yok sayıldı (eski rapor): %s", key)
                events.append("stale_finish_ignored")

        elif state == "IDLE" and self.armed:
            # Yazıcı boşta ama kayıt hâlâ 'yazdırılıyor': sonu kaçırılmış baskı.
            events.append(self._finalize_missed(gap, now))

        elif state == TERMINAL_FAIL:
            if self.armed:
                # FAILED raporu durduğu yüzdeyi taşıyorsa onu kullan (0 / 100 güvenilmez)
                try:
                    pct = float(percent) if percent is not None else 0.0
                except (TypeError, ValueError):
                    pct = 0.0
                if state == TERMINAL_FAIL and 0 < pct < 100 and pct > self.last_percent:
                    self.last_percent = pct
                self._finalize(TERMINAL_FAIL, self._end_time(gap, now))
                events.append("job_failed")
            elif self.last_state != state:
                log.info("RUNNING görülmeden gelen FAILED yok sayıldı: %s", key)
                events.append("stale_failed_ignored")

        self.last_state = state
        return events

    # -------------------------------------------------------------- AMS

    def _observe_ams(self, data: dict, state: str) -> bool:
        changed = False
        mapping = _ams_mapping(data)
        if mapping and mapping != self.ams_mapping:
            self.ams_mapping = mapping
            changed = True
        if state == "RUNNING":
            tray = _active_tray(data)
            if tray is not None and self.current_tray is not None and tray != self.current_tray:
                changed |= self._record_switch(self.current_tray, tray, _number(data.get("mc_percent")))
            if tray is not None:
                self.current_tray = tray
            if tray is not None and tray not in self.trays_used:
                self.trays_used.append(tray)
                changed = True
        return changed

    def _record_switch(self, old: TrayKey, new: TrayKey, pct: float) -> bool:
        """Baskı sürerken aktif slot değişti. Tek filamentli baskıda yeni slot aynı materyal ve
        renkteyse bu bir AMS Auto-Refill'dir (ilk makara bitti, yedeğe geçildi): geçiş ve yüzde kaydedilir."""
        if self.active_job_id is None:
            return False
        with session_scope(self.session_factory) as s:
            job = s.get(PrintJob, self.active_job_id)
            if job is None or job.status != "running":
                return False
            slots = {(sl.ams_id, sl.tray_id): sl for sl in s.query(AmsSlot).all()}
            src, dst = slots.get(old), slots.get(new)
            if src is None or dst is None:
                return False
            planned = [u for u in job.filaments if u.planned_g and not u.refill_from]
            channels = {k for k in self.ams_mapping if k is not None}
            if len(planned) > 1 or len(channels) > 1:
                return False  # çok renkli baskıda slot değişimi normaldir
            # Bitmiş slot tepsiyi boş bildirebilir: son bilinen materyal/renk kullanılır
            src_type = src.tray_type or src.last_tray_type or (planned[0].material if planned else "")
            src_color = src.tray_color or src.last_tray_color or (planned[0].color_hex if planned else "")
            if not dst.tray_type or not src_type or not src_color or not dst.tray_color:
                return False
            if normalize_material(src_type) != normalize_material(dst.tray_type):
                return False
            if color_distance(src_color, dst.tray_color) > self._settings(s).match_tolerance:
                return False
            from_spool = src.spool_id or src.last_spool_id or (planned[0].spool_id if planned else None)
            events = job.refills
            if any(e.get("from") == src.label and e.get("to") == dst.label for e in events):
                return False
            events.append({
                "from": src.label, "to": dst.label,
                "from_spool": from_spool, "to_spool": dst.spool_id,
                "pct": round(pct, 1), "at": as_utc(self.clock()).isoformat(),
            })
            job.refills = events
            self.last_refill = events[-1]
            log.info("Auto-Refill: #%s %s -> %s (%%%s)", job.id, src.label, dst.label, pct)
            return True

    def bind_ams(self) -> bool:
        """Kullanılan slotların makaralarını aktif baskı kaydına bağlar."""
        if self.active_job_id is None or not (self.trays_used or self.ams_mapping):
            return False
        with session_scope(self.session_factory) as s:
            job = s.get(PrintJob, self.active_job_id)
            if job is None or job.status != "running":
                return False
            # Uygulama kapanırsa kaybolmasın: eşleme ve kullanılan tepsiler kayıtta da tutulur
            if self.ams_mapping:
                job.ams_mapping_json = _keys_to_json(self.ams_mapping)
            if self.trays_used:
                job.trays_used_json = _keys_to_json(self.trays_used)
            return job_service.bind_ams_usage(s, job, self.trays_used, self.ams_mapping)

    # -------------------------------------------------------------- işlemler

    def _active_job(self, s: Session) -> Optional[PrintJob]:
        return s.get(PrintJob, self.active_job_id) if self.active_job_id is not None else None

    def _is_other_print(self, data: dict, state: str, now: datetime, gap: bool) -> bool:
        """Rapor, takip edilen baskıdan başka bir baskıya mı ait? (Aynı ad yeterli kanıt değildir.)"""
        key = _task_key(data)
        if key and self.task_key and key != self.task_key:
            return True
        with session_scope(self.session_factory) as s:
            job = self._active_job(s)
            if job is None:
                return False
            started, expected_end = job.started_at, job.expected_end
        current = print_id(data)
        if current and self.print_id:
            if current == self.print_id:
                return False
            return gap or started is None or now - started > SETTLE_TIME
        # Kimlik yok (yerel baskı / eski kayıt). Kesintisiz izleniyorsa aynı baskıdır; arada boşluk
        # varsa yüzde geri gitmişse ya da kayıt bu baskı başlamadan bitmiş olmalıysa yeni baskıdır.
        if not gap or state in (TERMINAL_OK, TERMINAL_FAIL):
            return False
        if state in ("PAUSE", "PREPARE") and key == self.task_key:
            return False  # kesinti sonrası kurtarma ekranı / ısınma: karar RUNNING'e kadar beklenir
        if _number(data.get("mc_percent")) + 5 < self.last_percent:
            return True
        return expected_end is not None and expected_end < now - _elapsed(data)

    def _adopt_print_id(self, current: str) -> None:
        if not current or current == self.print_id:
            return
        self.print_id = current
        with session_scope(self.session_factory) as s:
            job = self._active_job(s)
            if job is not None:
                job.printer_job_id = current

    def _end_time(self, gap: bool, upper: datetime) -> datetime:
        """Bitiş anı. Bitişi canlı görmediysek beklenen bitiş kullanılır (en geç `upper`)."""
        if not gap:
            return upper
        with session_scope(self.session_factory) as s:
            job = self._active_job(s)
            if job is None or job.expected_end is None:
                return upper
            end = min(job.expected_end, upper)
            return max(end, job.started_at) if job.started_at else end

    def _finalize_missed(self, gap: bool, upper: datetime) -> str:
        """`upper`: baskının en geç bitmiş olabileceği an (sonraki baskının başlangıcı ya da şimdi)."""
        with session_scope(self.session_factory) as s:
            job = self._active_job(s)
            expected = job.expected_end if job is not None else None
        ran_full_time = gap and expected is not None and expected <= upper
        end = self._end_time(gap, upper)
        note = MISSED_END_NOTE if gap else ""
        if self.last_percent >= ASSUME_COMPLETE_PCT or ran_full_time:
            log.info("Sonu kaçırılan baskı (%%%s) tamamlandı sayılıyor, bitiş: %s", self.last_percent, end)
            self._finalize(TERMINAL_OK, end, note, closed_by="missed")
            return "job_finished"
        self._finalize(TERMINAL_FAIL, end, note, closed_by="missed")
        return "job_failed"

    def _find_resumable(self, s: Session, data: dict, pct: float) -> Optional[PrintJob]:
        """Yazıcı, kapattığımız son baskıya kaldığı yerden devam ediyor mu? (elektrik kesintisi)

        Koşullar: aynı görev adı, kimlikler çelişmiyor, son kayıt bu, kapanış RESUME_WINDOW içinde,
        yazıcının raporladığı yüzde kapanıştaki yüzdeden geri değil (yeniden basım %0'dan başlar).
        Yazıcının açık FINISH'i ile kapanmış baskı asla yeniden açılmaz.
        """
        key = _task_key(data)
        if not key or pct < 1:
            return None
        last = s.query(PrintJob).order_by(PrintJob.started_at.desc(), PrintJob.id.desc()).first()
        if last is None or last.printer_task != key or last.status == "running":
            return None
        if not (last.status == "failed" or last.closed_by == "missed"):
            return None
        current = print_id(data)
        if current and last.printer_job_id and current != last.printer_job_id:
            return None
        now = as_utc(self.clock())
        if last.finished_at is None or now - last.finished_at > RESUME_WINDOW:
            return None
        closed_pct = last.closed_pct if last.closed_by else last.progress
        if pct + RESUME_TOLERANCE_PCT < closed_pct:
            return None
        return last

    def _start_job(self, data: dict, late: bool = False) -> str:
        """`late`: baskının başladığı an görülmedi (uygulama baskı sürerken açıldı).

        Olay adını döndürür: yeni kayıt -> "job_started", kesinti sonrası devam -> "job_resumed".
        """
        key = _task_key(data)
        name = (data.get("subtask_name") or "").strip()
        gcode_file = (data.get("gcode_file") or "").strip()
        plate = active_plate_index(gcode_file, name) or 1
        pct = _number(data.get("mc_percent"))
        if pct >= 100:
            pct = 0.0  # önceki baskıdan kalan değer
        with session_scope(self.session_factory) as s:
            resumable = self._find_resumable(s, data, pct)
            if resumable is not None:
                job_service.reopen_job(s, resumable, pct, RESUMED_NOTE)
                remaining = _number(data.get("mc_remaining_time"))
                if remaining > 0:
                    resumable.expected_end_at = as_utc(self.clock()) + timedelta(minutes=remaining)
                if print_id(data):
                    resumable.printer_job_id = print_id(data)
                self.armed = True
                self.active_job_id = resumable.id
                self.task_key = key
                self.print_id = resumable.printer_job_id or ""
                self.last_percent = pct
                self.ams_mapping = _keys_from_json(resumable.ams_mapping_json)
                self.trays_used = [k for k in _keys_from_json(resumable.trays_used_json) if k]
                self.current_tray = self.trays_used[-1] if self.trays_used else None
                job_id = resumable.id
        if resumable is not None:
            if self._observe_ams(data, "RUNNING"):
                self.bind_ams()
            log.info("Baskı kesinti sonrası devam ediyor: #%s %s (%%%s)", job_id, name, pct)
            return "job_resumed"
        with session_scope(self.session_factory) as s:
            job = job_service.create_running_job(
                s,
                name=name or "Adsız Baskı",
                file_name=gcode_file,
                plate_index=plate,
                source=self.source_provider(),
                started_at=as_utc(self.clock()) - (_elapsed(data) if late else timedelta(0)),
            )
            job.printer_task = key
            job.printer_job_id = print_id(data)
            job.progress = pct
            remaining = _number(data.get("mc_remaining_time"))
            if remaining > 0:
                job.expected_end_at = as_utc(self.clock()) + timedelta(minutes=remaining)
            job_id = job.id
        self.armed = True
        self.active_job_id = job_id
        self.task_key = key
        self.print_id = print_id(data)
        self.last_percent = pct
        self.trays_used = []
        self.ams_mapping = []
        self.current_tray = None
        if self._observe_ams(data, "RUNNING"):
            self.bind_ams()
        log.info("Baskı başladı: #%s %s", job_id, name)
        if self.on_job_started:
            try:
                self.on_job_started(job_id, {**data, "_late": late})
            except Exception:  # pragma: no cover - savunma
                log.exception("on_job_started hatası")
        return "job_started"

    def _update_progress(self, pct: float, now: datetime, remaining_min=None) -> None:
        if self.active_job_id is None:
            return
        with session_scope(self.session_factory) as s:
            job = s.get(PrintJob, self.active_job_id)
            if job is not None and job.status == "running":
                job.progress = pct
                if _number(remaining_min) > 0:
                    job.expected_end_at = now + timedelta(minutes=_number(remaining_min))

    def finalize_from_cloud(self, job_id: int, finished: bool, progress: float, finished_at: datetime, note: str) -> bool:
        """Bitişi MQTT'de görülmeyen (ör. okul ağı 8883'ü engelliyor) baskıyı Bambu Cloud görev
        durumuna göre kapatır. Aktif baskı buysa takip durumu da sıfırlanır. Kapatıldıysa True."""
        with self._lock:
            if self.active_job_id == job_id:
                if not finished:
                    self.last_percent = max(self.last_percent, progress)
                self._finalize(TERMINAL_OK if finished else TERMINAL_FAIL, finished_at, note, closed_by="cloud")
                return True
            with session_scope(self.session_factory) as s:
                job = s.get(PrintJob, job_id)
                if job is None or job.status != "running":
                    return False
                job.closed_by = "cloud"
                job_service.finalize_job(s, job, "finished" if finished else "failed",
                                         max(progress, job.progress or 0.0), self._settings(s), finished_at=finished_at)
                job.notes = f"{job.notes}\n{note}".strip()
            self.last_finalized_job_id = job_id
            return True

    def _finalize(self, terminal: str, finished_at: datetime, note: str = "", closed_by: str = "printer") -> None:
        self.bind_ams()  # son durumla bağla (bitişte de makara atansın)
        job_id = self.active_job_id
        self.last_finalized_job_id = job_id
        self.armed = False
        self.active_job_id = None
        self.task_key = ""
        self.print_id = ""
        if job_id is None:
            return
        with session_scope(self.session_factory) as s:
            job = s.get(PrintJob, job_id)
            if job is None or job.status != "running":
                return
            status = "finished" if terminal == TERMINAL_OK else "failed"
            # Sonu tahmin edilen baskıda gerçek yüzde saklanır (devam ederse karşılaştırmak için)
            job.closed_by = closed_by
            job.closed_pct = self.last_percent
            job_service.finalize_job(
                s, job, status, self.last_percent, self._settings(s), finished_at=finished_at
            )
            if note:
                job.notes = f"{job.notes}\n{note}".strip()
            log.info("Baskı kesinleşti: #%s %s (%%%s)", job_id, status, job.progress)
        self.last_percent = 0.0
        self.trays_used = []
        self.ams_mapping = []
        self.current_tray = None
