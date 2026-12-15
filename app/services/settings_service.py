"""Anahtar/değer ayarları (SQLite) + .env yedekleri."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Optional

from sqlalchemy.orm import Session

from app.config import AppConfig
from app.models import PrintJob, Setting, Spool
from app.timeutil import LOCAL_TZ_NAME, iso_utc, parse_iso, utcnow

log = logging.getLogger(__name__)

DEFAULTS: Dict[str, str] = {
    "printer_ip": "",
    "printer_serial": "",
    "access_code": "",
    "simulation_mode": "",  # "" = otomatik (bilgi yoksa simülasyon)
    "electricity_price": "3.0",  # TL / kWh
    "printer_power_w": "120",  # ortalama Watt
    "match_tolerance": "20",  # CIEDE2000 ΔE
    "default_critical_g": "150",
    "seeded": "",
    # Bambu Cloud oturumu: ham şifre ASLA saklanmaz, yalnızca oturum token'ı ve kullanıcı kimliği.
    "cloud_token": "",
    "cloud_uid": "",
    "cloud_email": "",
    "cloud_expires_at": "",
    # Yazıcı modeli: "" = otomatik. reported = yazıcının get_version yanıtındaki ad, cloud = bulut cihaz listesi
    "printer_model": "",
    "printer_model_reported": "",
    "printer_model_cloud": "",
    "onboarding_done": "",
    # ISO 4217 (TRY, USD, EUR …). Bir kez seçilip saklanır; arayüz dili onu ASLA değiştirmez (tüm tutarlar
    # bu birimde sayı olarak tutulur). "" = henüz seçilmedi: arayüz tarayıcının bölgesine göre seçip kaydeder.
    "currency": "",
    # Kullanıcının düzelttiği referans konut tarifeleri (JSON): {"TRY": 4.9}
    "reference_tariffs": "",
}

CLOUD_KEYS = ("cloud_token", "cloud_uid", "cloud_email", "cloud_expires_at")
SECRET_KEYS = ("access_code", "cloud_token")

BOOL_TRUE = {"1", "true", "yes", "on", "evet"}


def _raw_all(session: Session) -> Dict[str, str]:
    values = dict(DEFAULTS)
    for row in session.query(Setting).all():
        values[row.key] = row.value or ""
    return values


def get_value(session: Session, key: str) -> str:
    row = session.get(Setting, key)
    if row is None:
        return DEFAULTS.get(key, "")
    return row.value or ""


def set_value(session: Session, key: str, value: str) -> None:
    row = session.get(Setting, key)
    if row is None:
        session.add(Setting(key=key, value=str(value)))
    else:
        row.value = str(value)


def ensure_currency(session: Session) -> bool:
    """Bu sürümden önceki kurulumlar: para birimi boşken tutarlar Türkçe arayüzde TL gösteriliyordu,
    İngilizcede ise aynı sayılar dolar oluyordu. Gerçek veri varsa TRY bir kez kalıcı yapılır."""
    if get_value(session, "currency").strip() or get_value(session, "currency_checked"):
        return False
    has_data = (session.query(Spool.id).filter(Spool.is_sample.is_(False)).first() is not None
                or session.query(PrintJob.id).filter(PrintJob.is_sample.is_(False)).first() is not None)
    set_value(session, "currency_checked", "1")
    if has_data:
        set_value(session, "currency", "TRY")
        log.info("Para birimi boştu, mevcut veriler için TRY olarak sabitlendi.")
    return has_data


def save_printer_ip(session: Session, config: AppConfig, ip: str) -> None:
    """Yeni IP'yi veritabanına ve (orada da tanımlıysa) `.env` dosyasına yazar."""
    set_value(session, "printer_ip", ip)
    config.env_printer_ip = ip if config.env_printer_ip else ""
    try:
        text = config.env_path.read_text(encoding="utf-8")
        updated = re.sub(r"(?m)^(\s*(?:export\s+)?BAMBU_PRINTER_IP[ \t]*=)[ \t]*\S.*$", lambda m: m.group(1) + ip, text)
        if updated != text:
            config.env_path.write_text(updated, encoding="utf-8")
    except FileNotFoundError:
        pass
    except OSError as exc:
        log.warning(".env güncellenemedi (veritabanındaki IP geçerli): %s", exc)


def _to_float(value: str, default: float) -> float:
    try:
        return float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return default


@dataclass
class EffectiveSettings:
    printer_ip: str
    printer_serial: str
    access_code: str
    simulation: bool
    simulation_forced_reason: str
    electricity_price: float
    printer_power_w: float
    match_tolerance: float
    default_critical_g: float
    cloud_token: str = ""
    cloud_uid: str = ""
    cloud_email: str = ""
    cloud_expires_at: Optional[datetime] = None
    printer_model: str = ""
    printer_model_reported: str = ""
    printer_model_cloud: str = ""

    @property
    def has_lan_credentials(self) -> bool:
        return bool(self.printer_ip and self.printer_serial and self.access_code)

    @property
    def has_credentials(self) -> bool:
        """Gerçek moda geçilebilir mi: yerel ağ bilgileri ya da (seri no + Bambu Cloud oturumu)."""
        return self.has_lan_credentials or self.has_cloud

    @property
    def cloud_expired(self) -> bool:
        return self.cloud_expires_at is not None and self.cloud_expires_at <= utcnow()

    @property
    def has_cloud(self) -> bool:
        """Kullanılabilir Bambu Cloud oturumu (token + uid, süresi dolmamış) var mı?"""
        return bool(self.cloud_token and self.cloud_uid and self.printer_serial) and not self.cloud_expired


def effective(session: Session, config: AppConfig) -> EffectiveSettings:
    raw = _raw_all(session)
    ip = raw["printer_ip"].strip() or config.env_printer_ip
    serial = raw["printer_serial"].strip() or config.env_serial
    code = raw["access_code"].strip() or config.env_access_code
    cloud_ok = bool(raw["cloud_token"].strip() and raw["cloud_uid"].strip() and serial)
    if cloud_ok:
        expires = _safe_iso(raw["cloud_expires_at"])
        cloud_ok = expires is None or expires > utcnow()
    has_creds = bool(ip and serial and code) or cloud_ok
    sim_raw = raw["simulation_mode"].strip().lower()
    reason = ""
    if not has_creds:
        simulation = True
        reason = "Yazıcı IP / Seri No / Access Code eksik (ya da Bambu Cloud girişi + Seri No)"
    elif sim_raw == "":
        simulation = False
    else:
        simulation = sim_raw in BOOL_TRUE
    return EffectiveSettings(
        printer_ip=ip,
        printer_serial=serial,
        access_code=code,
        simulation=simulation,
        simulation_forced_reason=reason,
        electricity_price=_to_float(raw["electricity_price"], 3.0),
        printer_power_w=_to_float(raw["printer_power_w"], 120.0),
        match_tolerance=_to_float(raw["match_tolerance"], 20.0),
        default_critical_g=_to_float(raw["default_critical_g"], 150.0),
        cloud_token=raw["cloud_token"].strip(),
        cloud_uid=raw["cloud_uid"].strip(),
        cloud_email=raw["cloud_email"].strip(),
        cloud_expires_at=_safe_iso(raw["cloud_expires_at"]),
        printer_model=raw["printer_model"].strip(),
        printer_model_reported=raw["printer_model_reported"].strip(),
        printer_model_cloud=raw["printer_model_cloud"].strip(),
    )


def model_detection(eff: "EffectiveSettings"):
    from app.services import printer_models

    return printer_models.detect(eff.printer_serial, eff.printer_model, eff.printer_model_reported,
                                 eff.printer_model_cloud)


def _safe_iso(value: str) -> Optional[datetime]:
    try:
        return parse_iso(value.strip()) if value and value.strip() else None
    except ValueError:
        return None


def save_cloud_session(session: Session, token: str, uid: str, email: str, expires_at: Optional[datetime]) -> None:
    set_value(session, "cloud_token", token)
    set_value(session, "cloud_uid", uid)
    set_value(session, "cloud_email", email)
    set_value(session, "cloud_expires_at", iso_utc(expires_at) or "")


def clear_cloud_session(session: Session) -> None:
    for key in CLOUD_KEYS:
        set_value(session, key, "")


def public_view(session: Session, config: AppConfig) -> dict:
    from app.services import energy

    eff = effective(session, config)
    raw = _raw_all(session)
    detected = model_detection(eff)
    overrides = energy.parse_overrides(raw["reference_tariffs"])
    sim_raw = raw["simulation_mode"].strip().lower()
    return {
        "printer_ip": eff.printer_ip,
        "printer_serial": eff.printer_serial,
        "access_code_set": bool(eff.access_code),
        "access_code_masked": ("•" * len(eff.access_code)) if eff.access_code else "",
        "simulation_mode": eff.simulation,
        "simulation_requested": (sim_raw in BOOL_TRUE) if sim_raw else (not eff.has_credentials),
        "simulation_forced_reason": eff.simulation_forced_reason,
        "has_credentials": eff.has_credentials,
        "electricity_price": eff.electricity_price,
        "printer_power_w": eff.printer_power_w,
        "match_tolerance": eff.match_tolerance,
        "default_critical_g": eff.default_critical_g,
        # Token asla arayüze gönderilmez
        "cloud_logged_in": bool(eff.cloud_token and eff.cloud_uid),
        "cloud_email": eff.cloud_email,
        "cloud_uid": eff.cloud_uid,
        "cloud_expires_at": iso_utc(eff.cloud_expires_at),
        "cloud_expired": bool(eff.cloud_token) and eff.cloud_expired,
        "has_lan_credentials": eff.has_lan_credentials,
        "time_zone": LOCAL_TZ_NAME,  # arayüz tarihleri sunucunun saat diliminde gösterir
        "currency": raw["currency"].strip().upper(),
        "printer_model": eff.printer_model,
        "printer_model_detected": detected.as_dict(),
        # Elektrik referansı: modele göre ortalama güç, para birimine göre kWh tarifesi
        "electricity_hourly_cost": energy.hourly_cost(eff.printer_power_w, eff.electricity_price),
        "reference_tariffs": energy.tariffs(overrides),
        "reference_tariffs_custom": overrides,
        "model_avg_watts": energy.avg_watts(detected.model),
        "printer_model_options": _model_options(),
        # İlk kurulum sihirbazı: hiç yazıcı / bulut ayarı yoksa ve kullanıcı geçmediyse
        "needs_onboarding": not (eff.printer_ip or eff.printer_serial or eff.cloud_token)
        and raw["onboarding_done"].strip().lower() not in BOOL_TRUE,
    }


def _model_options() -> list:
    from app.services import printer_models

    return printer_models.picker_options()
