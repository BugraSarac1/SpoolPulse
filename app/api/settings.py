"""Ayarlar, bağlantı testi, yedekleme ve örnek veri endpoint'leri."""
from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app.context import AppContext, get_ctx, get_db
from app.models import AmsSlot, JobFilament, PrintJob, Project, Setting, Spool
from app.schemas import (
    CloudDeviceSelect, CloudLoginRequest, CloudVerifyRequest, ConnectionTestRequest, SettingsUpdate,
)
from app.services import bambu_cloud, discovery, energy, seed, settings_service
from app.services.ftps_client import check_ftps_connection
from app.services.mqtt_client import check_mqtt_connection
from app.timeutil import iso_utc, to_local, utcnow

router = APIRouter(prefix="/api", tags=["settings"])

MODE_KEYS = ("printer_ip", "printer_serial", "access_code", "simulation_mode")


@router.get("/settings")
def get_settings(db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    return settings_service.public_view(db, ctx.config)


@router.get("/settings/energy-suggestion")
def energy_suggestion(currency: str = "", db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    """"Yazıcı Modelime Göre Öner": algılanan modelin ortalama gücü + para biriminin referans tarifesi."""
    eff = settings_service.effective(db, ctx.config)
    code = (currency or settings_service.get_value(db, "currency") or "TRY").strip().upper()
    overrides = energy.parse_overrides(settings_service.get_value(db, "reference_tariffs"))
    return energy.suggestion(settings_service.model_detection(eff).model, code, overrides)


def _on_currency_change(s, old: str, new: str, adapt_price: bool) -> None:
    """Para birimi seçildi/değişti. Kayıtlı gerçek tutarlar dönüştürülmez (kur bilinmez; arayüz uyarır).
    - İlk seçimde kullanıcı elektrik fiyatını hiç girmediyse varsayılan (TL) fiyat yerine o para biriminin
      referans tarifesi kullanılır; aksi halde ör. "3 USD/kWh" gibi saçma bir değer kalırdı.
    - Örnek veriler (is_sample) yeni para birimine yaklaşık çevrilir."""
    overrides = energy.parse_overrides(settings_service.get_value(s, "reference_tariffs"))
    if adapt_price:
        tariff = energy.reference_tariff(new, overrides)
        if tariff is not None:
            settings_service.set_value(s, "electricity_price", str(tariff))
    seed.reprice_samples(s, old, new, overrides)


def _merge_tariffs(s, changes: dict) -> str:
    """Kullanıcı tarifelerini mevcutlarla birleştirir; null / negatif değer o para birimini varsayılana döndürür."""
    current = energy.parse_overrides(settings_service.get_value(s, "reference_tariffs"))
    for code, value in (changes or {}).items():
        code = (code or "").strip().upper()[:3]
        if not re.fullmatch(r"[A-Z]{3}", code):
            continue
        if value is None or value < 0:
            current.pop(code, None)
        else:
            current[code] = round(float(value), 4)
    return json.dumps(current, sort_keys=True) if current else ""


@router.put("/settings")
async def update_settings(body: SettingsUpdate, ctx: AppContext = Depends(get_ctx)):
    data = body.model_dump(exclude_unset=True)

    def _save():
        with ctx.session() as s:
            before = settings_service.effective(s, ctx.config)
            old_currency = settings_service.get_value(s, "currency").strip().upper()
            price_was_set = s.get(Setting, "electricity_price") is not None
            for key, value in data.items():
                if value is None:
                    continue
                if key == "access_code" and value == "":
                    continue  # boş gönderilirse mevcut kod korunur
                if key == "simulation_mode":
                    value = "true" if value else "false"
                if key == "reference_tariffs":
                    value = _merge_tariffs(s, value)
                if key == "currency":
                    value = str(value).strip().upper()
                settings_service.set_value(s, key, str(value).strip())
            s.flush()  # session.get, eklenmiş ama yazılmamış satırları görmez
            new_currency = settings_service.get_value(s, "currency").strip().upper()
            if new_currency and new_currency != old_currency:
                _on_currency_change(s, old_currency, new_currency,
                                    adapt_price=not old_currency and not price_was_set and "electricity_price" not in data)
            s.flush()
            after = settings_service.effective(s, ctx.config)
        mode_changed = (
            before.simulation != after.simulation
            or (not after.simulation and (
                before.printer_ip != after.printer_ip
                or before.printer_serial != after.printer_serial
                or before.access_code != after.access_code
            ))
        )
        return after, mode_changed

    after, mode_changed = await run_in_threadpool(_save)
    if mode_changed and ctx.config.start_services:
        await run_in_threadpool(ctx.manager.restart)
    elif "printer_model" in data:
        await run_in_threadpool(ctx.manager.refresh_model)
        ctx.manager.publish_status(force=True)
    with ctx.session() as s:
        view = settings_service.public_view(s, ctx.config)
    notice = ""
    if data.get("simulation_mode") is False and after.simulation:
        notice = "Gerçek moda geçmek için IP, Seri Numarası ve Access Code girilmelidir."
    view["notice"] = notice
    view["restarted"] = mode_changed
    ctx.bus.publish("settings_changed")
    return view


@router.post("/settings/clear-credentials")
async def clear_credentials(ctx: AppContext = Depends(get_ctx)):
    def _clear():
        with ctx.session() as s:
            for key in ("printer_ip", "printer_serial", "access_code"):
                settings_service.set_value(s, key, "")

    await run_in_threadpool(_clear)
    if ctx.config.start_services:
        await run_in_threadpool(ctx.manager.restart)
    with ctx.session() as s:
        return settings_service.public_view(s, ctx.config)


@router.post("/settings/test-connection")
async def test_connection(body: ConnectionTestRequest = ConnectionTestRequest(), ctx: AppContext = Depends(get_ctx)):
    eff = ctx.settings()
    ip = (body.printer_ip or eff.printer_ip or "").strip()
    sn = (body.printer_serial or eff.printer_serial or "").strip()
    code = (body.access_code or eff.access_code or "").strip()
    mqtt_res, ftps_res = await asyncio.gather(
        run_in_threadpool(check_mqtt_connection, ip, sn, code),
        run_in_threadpool(check_ftps_connection, ip, code),
    )
    return {"mqtt": mqtt_res, "ftps": ftps_res, "ok": mqtt_res["ok"] and ftps_res["ok"]}


@router.post("/settings/discover")
async def discover_printer(body: ConnectionTestRequest = ConnectionTestRequest(), ctx: AppContext = Depends(get_ctx)):
    """Yazıcıyı ağda arar. Kayıtlı seri numarası arandıysa bulunan IP kaydedilir ve bağlantı taşınır;
    formdaki henüz kaydedilmemiş bir seri numarası arandıysa yalnızca IP döner."""
    eff = ctx.settings()
    serial = (body.printer_serial or eff.printer_serial or "").strip()
    is_saved = bool(serial) and serial == eff.printer_serial
    # Kayıtlı kod yalnızca kayıtlı yazıcı için kullanılır
    code = (body.access_code or (eff.access_code if is_saved else "") or "").strip()
    found = await run_in_threadpool(discovery.discover, serial, code, eff.printer_ip)
    changed = False
    message = found.message
    if found.ok and is_saved:
        changed = await run_in_threadpool(ctx.manager.apply_discovered_ip, found.ip, eff)
        message += " – kaydedildi." if changed else " – kayıtlı adres zaten güncel." if found.ip == eff.printer_ip else ""
    elif found.ok:
        message += " – kullanmak için ayarları kaydedin."
    return {
        "ok": found.ok, "ip": found.ip, "previous_ip": eff.printer_ip, "method": found.method,
        "changed": changed, "message": message,
    }


# ------------------------------------------------------------------ Bambu Cloud hesabı
#
# Ham şifre yalnızca Bambu'ya giden istekte kullanılır; hiçbir yere yazılmaz / loglanmaz.
# Doğrulama kodu bekleyen giriş (e-posta + tfaKey) yalnızca bellekte tutulur.

PENDING_TTL_S = 15 * 60


def _pending(ctx: AppContext) -> dict:
    pending = getattr(ctx, "cloud_pending", None) or {}
    if pending and utcnow() - pending["at"] > timedelta(seconds=PENDING_TTL_S):
        ctx.cloud_pending = None
        return {}
    return pending


def _apply_mode_change(ctx: AppContext, before, logged_in: bool) -> None:
    """Giriş / çıkış ya da yazıcı seçimi simülasyon <-> gerçek mod geçişi gerektiriyorsa yeniden başlat."""
    if not ctx.config.start_services:
        return
    after = ctx.settings()
    if before.simulation != after.simulation or before.printer_serial != after.printer_serial:
        ctx.manager.restart()
    else:
        ctx.manager.cloud_changed(logged_in)


def _finish_login(ctx: AppContext, result: "bambu_cloud.LoginResult", email: str) -> dict:
    before = ctx.settings()
    with ctx.session() as s:
        settings_service.save_cloud_session(s, result.token, result.uid, email, result.expires_at)
    ctx.cloud_pending = None
    _apply_mode_change(ctx, before, True)
    ctx.bus.publish("settings_changed")
    with ctx.session() as s:
        view = settings_service.public_view(s, ctx.config)
    return {"status": "ok", "message": result.message, "settings": view}


def _cloud_call(fn, *args):
    try:
        return fn(*args)
    except bambu_cloud.CloudError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/cloud/login")
async def cloud_login(body: CloudLoginRequest, ctx: AppContext = Depends(get_ctx)):
    email = body.email.strip()
    result = await run_in_threadpool(_cloud_call, bambu_cloud.login, email, body.password)
    if result.status == "ok":
        return await run_in_threadpool(_finish_login, ctx, result, email)
    ctx.cloud_pending = {"email": email, "kind": result.status, "tfa_key": result.tfa_key, "at": utcnow()}
    return {"status": result.status, "message": result.message}


@router.post("/cloud/verify")
async def cloud_verify(body: CloudVerifyRequest, ctx: AppContext = Depends(get_ctx)):
    pending = _pending(ctx)
    if not pending:
        raise HTTPException(status_code=400, detail="Bekleyen giriş yok ya da süresi doldu; e-posta ve şifreyle yeniden giriş yapın.")
    if pending["kind"] == "tfa":
        result = await run_in_threadpool(_cloud_call, bambu_cloud.login_with_tfa, pending["tfa_key"], body.code)
    else:
        result = await run_in_threadpool(_cloud_call, bambu_cloud.login_with_code, pending["email"], body.code)
    return await run_in_threadpool(_finish_login, ctx, result, pending["email"])


@router.post("/cloud/resend-code")
async def cloud_resend_code(ctx: AppContext = Depends(get_ctx)):
    pending = _pending(ctx)
    if not pending or pending["kind"] != "verify_code":
        raise HTTPException(status_code=400, detail="Bekleyen e-posta doğrulaması yok.")
    await run_in_threadpool(_cloud_call, bambu_cloud.send_email_code, pending["email"])
    pending["at"] = utcnow()
    return {"status": "verify_code", "message": "Yeni doğrulama kodu gönderildi."}


@router.post("/cloud/logout")
async def cloud_logout(ctx: AppContext = Depends(get_ctx)):
    before = ctx.settings()

    def _clear():
        with ctx.session() as s:
            settings_service.clear_cloud_session(s)

    await run_in_threadpool(_clear)
    ctx.cloud_pending = None
    await run_in_threadpool(_apply_mode_change, ctx, before, False)
    ctx.bus.publish("settings_changed")
    with ctx.session() as s:
        return {"status": "logged_out", "message": "Bambu Cloud hesabından çıkış yapıldı.",
                "settings": settings_service.public_view(s, ctx.config)}


@router.get("/cloud/devices")
async def cloud_devices(ctx: AppContext = Depends(get_ctx)):
    """Hesaba bağlı yazıcılar (Access Code gönderilmez)."""
    eff = ctx.settings()
    if not eff.cloud_token:
        raise HTTPException(status_code=400, detail="Önce Bambu Cloud hesabına giriş yapın.")
    devices = await run_in_threadpool(_cloud_call, bambu_cloud.fetch_devices, eff.cloud_token)
    return {"devices": [d.public() for d in devices], "selected": eff.printer_serial}


@router.post("/cloud/select-device")
async def cloud_select_device(body: CloudDeviceSelect, ctx: AppContext = Depends(get_ctx)):
    """Bulut hesabındaki yazıcıyı kullan: Seri No, Access Code ve model otomatik doldurulur."""
    eff = ctx.settings()
    if not eff.cloud_token:
        raise HTTPException(status_code=400, detail="Önce Bambu Cloud hesabına giriş yapın.")
    devices = await run_in_threadpool(_cloud_call, bambu_cloud.fetch_devices, eff.cloud_token)
    device = next((d for d in devices if d.serial == body.serial.strip()), None)
    if device is None:
        raise HTTPException(status_code=404, detail="Bu yazıcı hesabınızda bulunamadı.")

    def _save():
        with ctx.session() as s:
            settings_service.set_value(s, "printer_serial", device.serial)
            if device.access_code:
                settings_service.set_value(s, "access_code", device.access_code)
            settings_service.set_value(s, "printer_model_cloud", device.product)
            settings_service.set_value(s, "onboarding_done", "true")

    await run_in_threadpool(_save)
    await run_in_threadpool(_apply_mode_change, ctx, eff, True)
    ctx.bus.publish("settings_changed")
    with ctx.session() as s:
        view = settings_service.public_view(s, ctx.config)
    name = device.product or device.name
    return {"ok": True, "message": f"Yazıcı seçildi: {name} ({device.serial})", "settings": view}


@router.post("/sync/cloud")
async def sync_cloud(ctx: AppContext = Depends(get_ctx)):
    return await run_in_threadpool(ctx.manager.sync_from_cloud)


@router.get("/backup/sqlite")
def backup_sqlite(ctx: AppContext = Depends(get_ctx)):
    fd, tmp_name = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    tmp = Path(tmp_name)
    src = sqlite3.connect(str(ctx.config.db_path))
    dst = sqlite3.connect(str(tmp))
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    name = f"spoolpulse_yedek_{to_local(utcnow()):%Y%m%d_%H%M}.db"
    return FileResponse(
        tmp,
        media_type="application/x-sqlite3",
        filename=name,
        background=BackgroundTask(lambda: tmp.unlink(missing_ok=True)),
    )


def _row(obj) -> dict:
    out = {}
    for col in obj.__table__.columns:
        val = getattr(obj, col.key)
        out[col.key] = iso_utc(val) if isinstance(val, datetime) else val
    return out


@router.get("/backup/json")
def backup_json(db: Session = Depends(get_db)):
    data = {
        "exported_at": iso_utc(utcnow()),
        "spools": [_row(x) for x in db.query(Spool).all()],
        "print_jobs": [_row(x) for x in db.query(PrintJob).all()],
        "job_filaments": [_row(x) for x in db.query(JobFilament).all()],
        "ams_slots": [_row(x) for x in db.query(AmsSlot).all()],
        "projects": [_row(x) for x in db.query(Project).all()],
        "project_jobs": [{"project_id": p.id, "job_id": j.id} for p in db.query(Project).all() for j in p.jobs],
        "settings": [
            {"key": s.key, "value": ("***" if s.key in settings_service.SECRET_KEYS and s.value else s.value)}
            for s in db.query(Setting).all()
        ],
    }
    name = f"spoolpulse_yedek_{to_local(utcnow()):%Y%m%d_%H%M}.json"
    return JSONResponse(
        content=json.loads(json.dumps(data, default=str)),
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.post("/sample-data/clear")
def clear_samples(db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    result = seed.clear_sample_data(db)
    db.commit()
    ctx.bus.publish("jobs_changed")
    ctx.bus.publish("spools_changed")
    ctx.manager.publish_status(force=True)
    return {"ok": True, **result, "message": f"{result['deleted_spools']} örnek makara ve {result['deleted_jobs']} örnek/simülasyon baskısı silindi."}
