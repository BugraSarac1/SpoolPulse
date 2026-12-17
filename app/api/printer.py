"""Canlı yazıcı durumu, SSE, AMS ve simülasyon kontrol endpoint'leri."""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.context import AppContext, get_ctx, get_db
from app.models import AmsSlot, Spool
from app.schemas import SimAmsChange, SlotAssignRequest
from app.services import ams as ams_service
from app.services import settings_service

router = APIRouter(prefix="/api", tags=["printer"])


@router.get("/health")
def health(ctx: AppContext = Depends(get_ctx)):
    # "app": the Windows tray launcher uses it to recognise a SpoolPulse server already on the port
    return {"ok": True, "app": "SpoolPulse", "mode": ctx.manager.mode, "connection": ctx.manager.connection}


@router.get("/status")
async def status(ctx: AppContext = Depends(get_ctx)):
    return await run_in_threadpool(ctx.manager.snapshot)


@router.get("/events")
async def events(request: Request, ctx: AppContext = Depends(get_ctx), once: bool = False):
    """Server-Sent Events: status / jobs_changed / spools_changed / toast."""
    queue = ctx.bus.subscribe()
    initial = await run_in_threadpool(ctx.manager.snapshot)

    async def stream():
        try:
            yield "retry: 3000\n\n"
            yield f"data: {json.dumps({'type': 'status', 'data': initial}, default=str, ensure_ascii=False)}\n\n"
            if once:
                return
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15)
                    yield f"data: {msg}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            ctx.bus.unsubscribe(queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@router.get("/debug/printer")
async def debug_printer(ctx: AppContext = Depends(get_ctx)):
    """Hızlı teşhis: son MQTT alanları, tracker durumu ve FTPS'teki son 10 .3mf dosyası."""
    return await run_in_threadpool(ctx.manager.debug_info)


@router.get("/ams")
def get_ams(db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    return ctx.manager.ams_view(db)


@router.post("/ams/{ams_id}/{tray_id}/assign")
def assign_slot(
    ams_id: int,
    tray_id: int,
    body: SlotAssignRequest,
    db: Session = Depends(get_db),
    ctx: AppContext = Depends(get_ctx),
):
    slot = db.query(AmsSlot).filter(AmsSlot.ams_id == ams_id, AmsSlot.tray_id == tray_id).first()
    if slot is None and ams_id == ams_service.EXTERNAL_AMS_ID and tray_id in (0, 1):
        slot = ams_service.ensure_external_slot(db, tray_id)  # yazıcı vt_tray göndermeden de bağlanabilir
    if slot is None:
        raise HTTPException(404, "AMS slotu bulunamadı")
    if body.spool_id is not None:
        spool = db.get(Spool, body.spool_id)
        if spool is None:
            raise HTTPException(404, "Makara bulunamadı")
        if spool.status != "active":
            raise HTTPException(409, "Sadece aktif makaralar bağlanabilir")
    ams_service.assign_slot(db, slot, body.spool_id)
    db.commit()
    ctx.manager.publish_status(force=True)
    return ctx.manager.ams_view(db)


@router.post("/ams/{ams_id}/{tray_id}/new-spool")
def new_spool_for_slot(ams_id: int, tray_id: int, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    """"+ Yeni Makara Ekle": slottan okunan materyal ve renkle 1000 g'lık makara oluşturup slota bağlar."""
    slot = db.query(AmsSlot).filter(AmsSlot.ams_id == ams_id, AmsSlot.tray_id == tray_id).first()
    if slot is None:
        raise HTTPException(404, "AMS slotu bulunamadı")
    if not slot.tray_type:
        raise HTTPException(409, "Slotta filament yok.")
    eff = settings_service.effective(db, ctx.config)
    spool = ams_service.create_spool_for_slot(db, slot, default_critical_g=eff.default_critical_g)
    db.commit()
    ctx.bus.publish("spools_changed")
    ctx.manager.publish_status(force=True)
    return {"spool_id": spool.id, "spool_label": spool.label,
            "message": f"Yeni makara eklendi ve {slot.label} slotuna bağlandı: {spool.label}",
            "ams": ctx.manager.ams_view(db)}


# ------------------------------------------------------------------ simülasyon


def _require_sim(ctx: AppContext):
    sim = ctx.manager.simulator
    if ctx.manager.mode != "simulation" or sim is None:
        raise HTTPException(409, "Simülasyon modu aktif değil.")
    return sim


@router.post("/sim/start")
async def sim_start(ctx: AppContext = Depends(get_ctx)):
    sim = _require_sim(ctx)
    try:
        info = await run_in_threadpool(sim.start_print)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    return {"ok": True, "message": f"Simülasyon baskısı başladı: {info['name']}", "job": info}


@router.post("/sim/start-multicolor")
async def sim_start_multicolor(ams: int = 4, external: bool = True, shuffle: bool = False,
                               ctx: AppContext = Depends(get_ctx)):
    """Çok renkli örnek baskı: `ams` AMS slotu (0-4) + isteğe bağlı Harici Makara.

    Varsayılan 5 renk (4 AMS + 1 Harici). Canlı takip -> bitiş -> her makaradan ayrı düşüm.
    """
    sim = _require_sim(ctx)
    if not 0 <= ams <= 4:
        raise HTTPException(422, "AMS slot sayısı 0-4 olmalı")
    try:
        info = await run_in_threadpool(lambda: sim.start_multicolor_print(ams_count=ams, external=external, shuffle=shuffle))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    n = len(info["filaments"])
    return {"ok": True, "message": f"{n} renkli simülasyon baskısı başladı: {info['name']}", "job": info}


@router.post("/sim/power-loss")
async def sim_power_loss(outcome: str = "resume", ctx: AppContext = Depends(get_ctx)):
    """Baskı sırasında elektrik kesintisi: resume (devam) | cancel (iptal) | idle (kurtarma yok)."""
    sim = _require_sim(ctx)
    try:
        info = await run_in_threadpool(sim.power_loss, outcome)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(409, str(exc))
    text = {"resume": "elektrik gelince baskı devam edecek", "cancel": "elektrik gelince baskı iptal edilecek",
            "idle": "elektrik gelince yazıcı boşta kalacak (kurtarma yok)"}[outcome]
    return {"ok": True, "message": f"Elektrik kesildi (%{info['percent']}); {text}.", **info}


@router.post("/sim/fail")
async def sim_fail(ctx: AppContext = Depends(get_ctx)):
    sim = _require_sim(ctx)
    try:
        info = await run_in_threadpool(sim.request_fail, 40.0)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    return {"ok": True, **info}


@router.post("/sim/ams-change")
async def sim_ams_change(body: SimAmsChange = SimAmsChange(), ctx: AppContext = Depends(get_ctx)):
    sim = _require_sim(ctx)
    result = await run_in_threadpool(sim.change_ams_slot, body.slot, body.tray_type, body.color)
    label = "Harici Makara" if result.get("external") else f"AMS A{result['slot'] + 1}"
    desc = f"{result['tray_type']} #{result['tray_color']}" if result["tray_type"] else "boş"
    return {"ok": True, "message": f"{label} → {desc}", "slot": result}
