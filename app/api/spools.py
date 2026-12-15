"""Makara envanteri endpoint'leri."""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.context import AppContext, get_ctx, get_db
from app.models import AmsSlot, Spool
from app.schemas import AdjustRequest, SpoolCreate, SpoolOut, SpoolUpdate
from app.services import ams as ams_service
from app.services import settings_service

router = APIRouter(prefix="/api/spools", tags=["spools"])


def _changed(ctx: AppContext, db: Session) -> None:
    eff = settings_service.effective(db, ctx.config)
    ams_service.rematch_all(db, eff.match_tolerance)
    db.commit()
    ctx.bus.publish("spools_changed")
    ctx.manager.publish_status(force=True)


def _get(db: Session, spool_id: int) -> Spool:
    spool = db.get(Spool, spool_id)
    if spool is None:
        raise HTTPException(404, "Makara bulunamadı")
    return spool


@router.get("", response_model=List[SpoolOut])
def list_spools(
    material: Optional[str] = None,
    status: Optional[str] = None,
    q: Optional[str] = None,
    db: Session = Depends(get_db),
):
    query = db.query(Spool)
    if material:
        query = query.filter(Spool.material == material)
    if status and status != "all":
        query = query.filter(Spool.status == status)
    if q:
        like = f"%{q}%"
        query = query.filter(
            or_(Spool.brand.ilike(like), Spool.color_name.ilike(like), Spool.notes.ilike(like), Spool.material.ilike(like))
        )
    order = {"active": 0, "empty": 1, "archived": 2}
    return sorted(query.all(), key=lambda s: (order.get(s.status, 3), s.material, s.color_name, s.id))


@router.post("", response_model=SpoolOut, status_code=201)
def create_spool(body: SpoolCreate, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    data = body.model_dump()
    if data.get("remaining_g") is None:
        data["remaining_g"] = data["initial_weight_g"]
    spool = Spool(**data)
    db.add(spool)
    db.flush()
    _changed(ctx, db)
    return spool


@router.get("/{spool_id}", response_model=SpoolOut)
def get_spool(spool_id: int, db: Session = Depends(get_db)):
    return _get(db, spool_id)


@router.put("/{spool_id}", response_model=SpoolOut)
def update_spool(spool_id: int, body: SpoolUpdate, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    spool = _get(db, spool_id)
    for key, value in body.model_dump(exclude_unset=True).items():
        if value is not None:
            setattr(spool, key, value)
    if spool.status != "active":
        for slot in db.query(AmsSlot).filter(AmsSlot.spool_id == spool.id).all():
            slot.spool_id = None
            slot.match_status = "nomatch" if slot.tray_type else "empty"
    _changed(ctx, db)
    return spool


@router.delete("/{spool_id}", status_code=204)
def delete_spool(spool_id: int, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    spool = _get(db, spool_id)
    for slot in db.query(AmsSlot).filter(AmsSlot.spool_id == spool.id).all():
        slot.spool_id = None
        slot.match_status = "nomatch" if slot.tray_type else "empty"
    db.delete(spool)
    db.flush()
    _changed(ctx, db)
    ctx.bus.publish("jobs_changed")


@router.post("/{spool_id}/adjust", response_model=SpoolOut)
def adjust_spool(spool_id: int, body: AdjustRequest, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    spool = _get(db, spool_id)
    spool.remaining_g = round(max(0.0, spool.remaining_g + body.delta_g), 2)
    if spool.status == "empty" and spool.remaining_g > 0:
        spool.status = "active"
    _changed(ctx, db)
    return spool


@router.post("/{spool_id}/mark-empty", response_model=SpoolOut)
def mark_empty(spool_id: int, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    spool = _get(db, spool_id)
    spool.status = "empty"
    spool.remaining_g = 0.0
    for slot in db.query(AmsSlot).filter(AmsSlot.spool_id == spool.id).all():
        slot.spool_id = None
        slot.match_status = "nomatch" if slot.tray_type else "empty"
    _changed(ctx, db)
    return spool
