"""Simülasyon (Mock) yazıcı.

Gerçek yazıcının MQTT `print` raporlarını aynı formatta üretir ve uygulamanın
gerçek veri hattından (birleştirme -> AMS eşleştirme -> durum makinesi) geçirir.
Her baskı başında gerçek formatta bir `.gcode.3mf` üretilir ve gerçek parser'dan geçer.
"""
from __future__ import annotations

import logging
import random
import threading
import time
from typing import Callable, List, Optional

from app.services.threemf_builder import FilamentSpec, build_3mf

log = logging.getLogger(__name__)

PROJECT_NAMES = [
    "Kablo Düzenleyici",
    "Telefon Standı",
    "Saksı v3",
    "3DBenchy",
    "Kulaklık Askısı",
    "Masa Organizeri",
    "Dişli Seti",
    "Raspberry Pi Kutusu",
    "Anahtarlık",
    "Duvar Kancası",
]

# Yazıcı ekranındaki generic renk paletinden örnekler (tray_type, RRGGBB)
AMS_PRESETS = [
    ("PLA", "000000"),
    ("PLA", "FFFFFF"),
    ("PLA", "FF6A13"),
    ("PETG", "000000"),
    ("PLA", "1E5AC8"),
    ("PLA", "00AE42"),  # envanterde yok -> eşleşme yok
    ("PETG", "F4EE2A"),  # envanterde yok
    ("PLA", "F98C36"),
    ("", ""),  # boş slot
]

# 5 renkli örnek baskıda boş slotlara takılan varsayılanlar (örnek envanterle eşleşir)
MULTICOLOR_DEFAULTS = [("PLA", "000000"), ("PLA", "FFFFFF"), ("PLA", "FF6A13"), ("PETG", "000000")]
EXTERNAL_DEFAULT = ("PLA", "1E5AC8")
EXTERNAL_TRAY = 254  # MQTT'de harici makaranın tepsi kodu (tray_now / ams_mapping)

TEMPS = {"PLA": (220, 55), "PETG": (250, 70), "ABS": (260, 90), "ASA": (260, 90), "TPU": (230, 45), "PA": (280, 90)}


class PrinterSimulator:
    def __init__(
        self,
        emit: Callable[[dict], None],
        tick: float = 0.5,
        on_status: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self.emit = emit
        self.tick = tick
        self.on_status = on_status  # bağlantı durumu (elektrik kesintisinde "disconnected")
        self.offline = False  # yazıcının elektriği yok: rapor gönderilmez
        self._suspended = False  # kesinti / açılış senaryosu sürerken normal döngü ilerlemez
        self.power_events: List[str] = []
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.trays: List[dict] = [
            {"tray_type": "PLA", "tray_color": "000000"},
            {"tray_type": "PLA", "tray_color": "FFFFFF"},
            {"tray_type": "PLA", "tray_color": "FF6A13"},
            {"tray_type": "PETG", "tray_color": "000000"},
        ]
        # Harici makara (vt_tray): yazıcı ekranından seçilen tür/renk; boşsa tray_type ""
        self.external: dict = {"tray_type": "", "tray_color": ""}
        self.tray_now = 255
        self.tray_sequence: List[int] = []  # baskı boyunca sırayla aktif olan tepsiler (renk değişimi)
        self.ams_mapping: List[int] = []
        self.gcode_state = "IDLE"
        self.percent = 0
        self.subtask_name = ""
        self.last_subtask = "Eski Baskı"
        self.gcode_file = ""
        self.prediction_s = 0
        self.total_layers = 0
        self.nozzle = 26.0
        self.bed = 25.0
        self.nozzle_target = 0
        self.bed_target = 0
        self.fail_at: Optional[float] = None
        self.current_3mf: Optional[bytes] = None
        self._phase_started = 0.0
        self._run_seconds = 13.0
        self._prepare_seconds = 2.0
        self._preset_cursor = 0

    # ---------------------------------------------------------------- yaşam döngüsü

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="bambu-sim", daemon=True)
        self._thread.start()
        self.publish()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    @property
    def is_printing(self) -> bool:
        return self.gcode_state in ("PREPARE", "RUNNING", "PAUSE")

    @property
    def busy(self) -> bool:
        """Baskı ya da elektrik kesintisi senaryosu sürüyor."""
        return self.is_printing or self._suspended

    # ---------------------------------------------------------------- rapor

    def build_report(self) -> dict:
        with self._lock:
            remaining = int(self.prediction_s * (1 - self.percent / 100) / 60) if self.is_printing else 0
            layer = int(round(self.total_layers * self.percent / 100)) if self.total_layers else 0
            trays = []
            for i, t in enumerate(self.trays):
                if t["tray_type"]:
                    trays.append(
                        {
                            "id": str(i),
                            "tray_type": t["tray_type"],
                            "tray_sub_brands": "",
                            "tray_color": t["tray_color"] + "FF",
                            "tray_info_idx": "GFL99",
                            "remain": -1,
                            "nozzle_temp_min": "190",
                            "nozzle_temp_max": "240",
                        }
                    )
                else:
                    trays.append({"id": str(i)})
            return {
                "print": {
                    "command": "push_status",
                    "gcode_state": self.gcode_state,
                    "mc_percent": int(self.percent),
                    "mc_remaining_time": remaining,
                    "layer_num": layer,
                    "total_layer_num": self.total_layers,
                    "subtask_name": self.subtask_name or self.last_subtask,
                    "gcode_file": self.gcode_file,
                    "nozzle_temper": round(self.nozzle, 1),
                    "nozzle_target_temper": self.nozzle_target,
                    "bed_temper": round(self.bed, 1),
                    "bed_target_temper": self.bed_target,
                    "chamber_temper": 28,
                    "spd_lvl": 2,
                    "wifi_signal": "-48dBm",
                    "print_error": 0,
                    "ams": {
                        "ams": [{"id": "0", "humidity": "4", "temp": "24.5", "tray": trays}],
                        "ams_exist_bits": "1",
                        "tray_exist_bits": "".join("1" if t["tray_type"] else "0" for t in self.trays),
                        "tray_now": str(self.tray_now),
                    },
                    "vt_tray": self._vt_tray(),
                }
            }

    def _vt_tray(self) -> dict:
        ext = self.external
        return {
            "id": str(EXTERNAL_TRAY),
            "tray_type": ext["tray_type"],
            "tray_color": (ext["tray_color"] + "FF") if ext["tray_type"] else "00000000",
            "tray_info_idx": "GFL99" if ext["tray_type"] else "",
            "remain": -1,
        }

    def _project_file_echo(self) -> dict:
        """Gerçek yazıcı baskı komutunu bu şekilde yankılar: filament -> slot eşlemesi buradadır."""
        return {
            "print": {
                "command": "project_file",
                "subtask_name": self.subtask_name,
                "param": "Metadata/plate_1.gcode",
                "url": f"file:///sdcard/{self.gcode_file}",
                "use_ams": True,
                "ams_mapping": list(self.ams_mapping),
            }
        }

    def publish(self) -> None:
        if self.offline:
            return
        try:
            self.emit(self.build_report())
        except Exception:  # pragma: no cover
            log.exception("Simülasyon raporu işlenemedi")

    # ---------------------------------------------------------------- komutlar

    def start_print(self, fail_at: Optional[float] = None, run_seconds: float = 13.0) -> dict:
        with self._lock:
            if self.busy:
                raise RuntimeError("Zaten devam eden bir simülasyon baskısı / kesinti senaryosu var.")
            loaded = [(i, t) for i, t in enumerate(self.trays) if t["tray_type"]]
            if not loaded:
                raise RuntimeError("AMS'te yüklü filament yok. Önce bir slot rengini değiştirin.")
            count = 1 if len(loaded) == 1 or random.random() < 0.6 else 2
            chosen = random.sample(loaded, count)
            filaments = [
                FilamentSpec(type=t["tray_type"], color="#" + t["tray_color"], used_g=round(random.uniform(8, 65), 2))
                for _, t in chosen
            ]
            name = random.choice(PROJECT_NAMES)
            prev_subtask = self._prepare_job(name, filaments, [i for i, _ in chosen], fail_at, run_seconds)
        return self._begin(name, filaments, prev_subtask)

    def start_multicolor_print(
        self,
        fail_at: Optional[float] = None,
        run_seconds: float = 15.0,
        ams_count: int = 4,
        external: bool = True,
        slots: Optional[List[int]] = None,
        shuffle: bool = False,
    ) -> dict:
        """Çok renkli örnek baskı: `ams_count` AMS slotu (+ isteğe bağlı Harici Makara), her biri ayrı gramajla.

        Örnekler: 2 renk = 1 AMS + Harici ya da 2 AMS; 5 renk = 4 AMS + Harici.
        `shuffle=True`: slotlar rastgele ve bitişik olmayabilir (ör. A1 + A3), filament numaraları da
        slotlara karışık sırayla eşlenir (1. filament A3 olabilir) - gerçek projelerdeki gibi.
        Boş AMS slotlarına ve boş harici makaraya varsayılan filament takılır (örnek envanterle eşleşir).
        """
        ams_count = max(0, min(4, int(ams_count)))
        if ams_count + (1 if external else 0) < 1:
            raise RuntimeError("En az bir filament (AMS slotu ya da harici makara) seçilmeli.")
        with self._lock:
            if self.busy:
                raise RuntimeError("Zaten devam eden bir simülasyon baskısı / kesinti senaryosu var.")
            if slots is None:
                # karışık modda rastgele (bitişik olmayabilir, ör. A1 + A3), değilse A1'den sırayla
                slots = sorted(random.sample(range(4), ams_count)) if shuffle else list(range(ams_count))
            slots = [int(x) for x in slots][:4]
            trays = list(slots) + ([EXTERNAL_TRAY] if external else [])
            if shuffle:
                random.shuffle(trays)  # proje filament sırası slot sırasıyla aynı olmak zorunda değil
            for i in slots:
                if not self.trays[i]["tray_type"]:
                    ttype, color = MULTICOLOR_DEFAULTS[i]
                    self.trays[i] = {"tray_type": ttype, "tray_color": color}
            if external and not self.external["tray_type"]:
                self.external = {"tray_type": EXTERNAL_DEFAULT[0], "tray_color": EXTERNAL_DEFAULT[1]}
            sources = [self.external if t == EXTERNAL_TRAY else self.trays[t] for t in trays]
            # Ana renk en çok, vurgu renkleri daha az; değerler model + flush + temizleme kulesi toplamı
            grams = [round(random.uniform(18, 40), 2)] + [round(random.uniform(4, 16), 2) for _ in trays[1:]]
            filaments = [
                FilamentSpec(type=t["tray_type"], color="#" + t["tray_color"], used_g=g, filament_id=i + 1)
                for i, (t, g) in enumerate(zip(sources, grams))
            ]
            n = len(trays)
            parts = [f"{len(slots)} AMS"] if slots else []
            if external:
                parts.append("Harici")
            name = f"{n} Renkli ({' + '.join(parts)}) - " + random.choice(PROJECT_NAMES)
            prev_subtask = self._prepare_job(name, filaments, trays, fail_at, run_seconds)
        self.publish()  # yeni AMS / harici makara durumu eşleştirmeden geçsin
        return self._begin(name, filaments, prev_subtask)

    def _prepare_job(self, name, filaments, trays: List[int], fail_at, run_seconds) -> str:
        """Kilit altında çağrılır. Baskı dosyasını üretir, eşlemeyi ayarlar; önceki baskının adını döndürür."""
        self.prediction_s = random.randint(25, 160) * 60
        self.current_3mf = build_3mf(name, filaments, prediction_s=self.prediction_s)
        self.subtask_name = name
        self.gcode_file = f"{name}.gcode.3mf"
        self.total_layers = random.randint(80, 320)
        self.ams_mapping = list(trays)
        self.tray_sequence = list(dict.fromkeys(trays))
        self.tray_now = 255  # ısınma sırasında filament yüklü değil
        first = trays[0]
        mat = self.external["tray_type"] if first == EXTERNAL_TRAY else self.trays[first]["tray_type"]
        self.nozzle_target, self.bed_target = TEMPS.get(mat, (220, 55))
        self.fail_at = fail_at
        self._run_seconds = run_seconds
        return self.last_subtask

    def _begin(self, name: str, filaments: List[FilamentSpec], prev_subtask: str) -> dict:
        # Gerçek yazıcı davranışı: yeni baskı başında eski FINISH tekrar yayınlanır.
        with self._lock:
            self.gcode_state = "FINISH"
            self.percent = 100
            saved_name = self.subtask_name
            self.subtask_name = prev_subtask
        self.publish()
        with self._lock:
            self.subtask_name = saved_name
            echo = self._project_file_echo()
        self._emit(echo)
        with self._lock:
            self.gcode_state = "PREPARE"
            self.percent = 0
            self._phase_started = time.monotonic()
        self.publish()
        return {
            "name": name,
            "filaments": [dict(f.__dict__) for f in filaments],
            "ams_mapping": list(self.ams_mapping),
            "prediction_s": self.prediction_s,
        }

    def _emit(self, report: dict) -> None:
        try:
            self.emit(report)
        except Exception:  # pragma: no cover
            log.exception("Simülasyon raporu işlenemedi")

    # ---------------------------------------------------------------- elektrik kesintisi

    def power_loss(self, outcome: str = "resume", offline_s: float = 4.0, prompt_s: float = 3.0,
                   wait: bool = False) -> dict:
        """Baskı sırasında elektrik kesintisi.

        Gerçek yazıcıda gözlenebilecek en zor sıra taklit edilir:
          1) Elektrik gider: rapor gelmez, bağlantı kopar.
          2) Elektrik gelir, yazıcı açılır: AMS tepsileri bir an boş, durum IDLE ve %0.
          3) Kurtarma ekranı (Power Loss Recovery): PAUSE, önce %0 sonra kaldığı yüzde.
          4) `outcome="resume"`: kaldığı yüzdeden RUNNING -> FINISH.
             `outcome="cancel"`: kullanıcı devam etmez -> FAILED (kaldığı yüzde).
             `outcome="idle"`: kurtarma yok, yazıcı IDLE'da kalır.
        """
        if outcome not in ("resume", "cancel", "idle"):
            raise ValueError("outcome: resume | cancel | idle")
        with self._lock:
            if self._suspended:
                raise RuntimeError("Zaten bir kesinti senaryosu sürüyor.")
            if self.gcode_state != "RUNNING":
                raise RuntimeError("Elektrik kesintisi için önce bir baskı başlatın (RUNNING).")
            self._suspended = True
            saved = {"percent": self.percent, "trays": [dict(t) for t in self.trays], "external": dict(self.external),
                     "tray_now": self.tray_now}
        t = threading.Thread(target=self._power_cycle, args=(outcome, saved, offline_s, prompt_s),
                             daemon=True, name="sim-power-loss")
        t.start()
        if wait:
            t.join()
        return {"outcome": outcome, "percent": saved["percent"]}

    def _status(self, status: str, detail: str) -> None:
        self.power_events.append(status)
        if self.on_status:
            try:
                self.on_status(status, detail)
            except Exception:  # pragma: no cover
                log.exception("Simülasyon bağlantı durumu bildirilemedi")

    def _power_cycle(self, outcome: str, saved: dict, offline_s: float, prompt_s: float) -> None:
        try:
            # 1) elektrik yok
            with self._lock:
                self.offline = True
                self.nozzle_target = self.bed_target = 0
            self._status("disconnected", "Yazıcıya ulaşılamıyor (simüle elektrik kesintisi)")
            self._stop.wait(offline_s)
            # 2) açılış: AMS boş, IDLE %0
            with self._lock:
                self.offline = False
                self.trays = [{"tray_type": "", "tray_color": ""} for _ in self.trays]
                self.external = {"tray_type": "", "tray_color": ""}
                self.gcode_state, self.percent, self.tray_now = "IDLE", 0, 255
                self.nozzle, self.bed = 25.0, 24.0
            self._status("simulation", "Simülasyon: yazıcı yeniden açıldı")
            self.publish()
            self._stop.wait(0.8)
            # 3) AMS okundu, kurtarma ekranı
            with self._lock:
                self.trays = saved["trays"]
                self.external = saved["external"]
                self.gcode_state, self.percent = "PAUSE", 0
            self.publish()
            self._stop.wait(0.5)
            with self._lock:
                self.percent = saved["percent"]
            self.publish()
            self._stop.wait(prompt_s)
            # 4) sonuç
            with self._lock:
                if outcome == "resume":
                    self.gcode_state = "RUNNING"
                    self.tray_now = saved["tray_now"]
                    self.nozzle_target, self.bed_target = TEMPS.get("PLA", (220, 55))
                    # ilerleme kaldığı yerden sürsün
                    self._phase_started = time.monotonic() - self._run_seconds * saved["percent"] / 100.0
                elif outcome == "cancel":
                    self.gcode_state = "FAILED"
                    self.percent = saved["percent"]
                    self._end_print()
                else:
                    self.gcode_state, self.percent = "IDLE", 0
                    self._end_print()
            self.publish()
        finally:
            with self._lock:
                self._suspended = False
                self.offline = False

    def request_fail(self, at_percent: float = 40.0) -> dict:
        with self._lock:
            if self.is_printing:
                # %40 geçildiyse hemen iptal et
                self.fail_at = float(max(at_percent, self.percent))
                return {"message": f"Baskı %{int(self.fail_at)} seviyesinde iptal edilecek."}
        started = self.start_print(fail_at=at_percent)
        return {"message": f"Yeni baskı başlatıldı, %{int(at_percent)} seviyesinde iptal edilecek.", "job": started}

    def change_ams_slot(self, slot: Optional[int] = None, tray_type: Optional[str] = None, color: Optional[str] = None) -> dict:
        """`slot`: 0-3 AMS A1-A4, 4 harici makara (vt_tray)."""
        with self._lock:
            if slot is None:
                slot = random.randrange(len(self.trays))
            slot = max(0, min(len(self.trays), int(slot)))
            target = self.external if slot == len(self.trays) else self.trays[slot]
            if tray_type is None:
                current = (target["tray_type"], target["tray_color"])
                for _ in range(len(AMS_PRESETS)):
                    preset = AMS_PRESETS[self._preset_cursor % len(AMS_PRESETS)]
                    self._preset_cursor += 1
                    if preset != current:
                        break
                tray_type, color = preset
            value = {"tray_type": tray_type or "", "tray_color": (color or "").lstrip("#").upper()[:6]}
            if slot == len(self.trays):
                self.external = value
            else:
                self.trays[slot] = value
            result = {"slot": slot, "external": slot == len(self.trays), **value}
        self.publish()
        return result

    # ---------------------------------------------------------------- döngü

    def _approach(self, current: float, target: float, rate: float) -> float:
        goal = target if target else 25.0
        return current + (goal - current) * rate + random.uniform(-0.3, 0.3)

    def _step(self) -> None:
        with self._lock:
            now = time.monotonic()
            if self.gcode_state == "PREPARE":
                if now - self._phase_started >= self._prepare_seconds:
                    self.gcode_state = "RUNNING"
                    self._phase_started = now
            elif self.gcode_state == "RUNNING":
                elapsed = now - self._phase_started
                self.percent = min(100, int(elapsed / self._run_seconds * 100))
                if self.tray_sequence:
                    # Çok renkli baskı: katmanlar ilerledikçe aktif tepsi (renk) değişir
                    idx = min(len(self.tray_sequence) - 1, int(self.percent / 100 * len(self.tray_sequence)))
                    self.tray_now = self.tray_sequence[idx]
                if self.fail_at is not None and self.percent >= self.fail_at:
                    self.percent = int(self.fail_at)
                    self.gcode_state = "FAILED"
                    self._end_print()
                elif self.percent >= 100:
                    self.gcode_state = "FINISH"
                    self._end_print()
            heating = self.is_printing
            self.nozzle = self._approach(self.nozzle, self.nozzle_target if heating else 0, 0.35 if heating else 0.08)
            self.bed = self._approach(self.bed, self.bed_target if heating else 0, 0.3 if heating else 0.05)
        self.publish()

    def _end_print(self) -> None:
        self.last_subtask = self.subtask_name
        self.tray_sequence = []
        self.fail_at = None
        self.nozzle_target = 0
        self.bed_target = 0
        self.tray_now = 255

    def _loop(self) -> None:
        idle_counter = 0
        while not self._stop.is_set():
            if self._suspended:
                pass  # kesinti senaryosu kendi raporlarını gönderiyor
            elif self.is_printing:
                self._step()
                idle_counter = 0
            else:
                idle_counter += 1
                if idle_counter >= max(1, int(2.0 / self.tick)):  # boştayken ~2 sn'de bir
                    self._step()
                    idle_counter = 0
            self._stop.wait(self.tick)
