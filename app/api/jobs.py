"""Baskı geçmişi, atama, yükleme ve FTPS senkronizasyon endpoint'leri."""
from __future__ import annotations

from datetime import timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.context import AppContext, get_ctx, get_db
from app.models import JobFilament, PrintJob, Spool, utcnow
from app.schemas import AssignRequest, FilamentAssignRequest, JobOut, JobUpdate, ManualJobCreate
from app.services import jobs as job_service
from app.services import settings_service
from app.services.threemf_parser import ThreeMFError, normalize_hex, parse_3mf
from app.timeutil import as_utc

router = APIRouter(prefix="/api", tags=["jobs"])

MAX_UPLOAD = 200 * 1024 * 1024


def _get(db: Session, job_id: int) -> PrintJob:
    job = db.get(PrintJob, job_id)
    if job is None:
        raise HTTPException(404, "Baskı bulunamadı")
    return job


def _notify(ctx: AppContext) -> None:
    ctx.bus.publish("jobs_changed")
    ctx.bus.publish("spools_changed")
    ctx.manager.publish_status(force=True)


@router.get("/jobs", response_model=List[JobOut])
def list_jobs(
    status: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = 500,
    db: Session = Depends(get_db),
):
    query = db.query(PrintJob)
    if status == "unassigned":
        query = query.filter(PrintJob.needs_assignment.is_(True))
    elif status in ("finished", "failed", "running"):
        query = query.filter(PrintJob.status == status)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(PrintJob.name.ilike(like), PrintJob.file_name.ilike(like), PrintJob.notes.ilike(like)))
    return (
        query.order_by(PrintJob.finished_at.is_(None).desc(), PrintJob.finished_at.desc(), PrintJob.id.desc())
        .limit(max(1, min(limit, 5000)))
        .all()
    )


@router.get("/jobs/unassigned", response_model=List[JobOut])
def list_unassigned(db: Session = Depends(get_db)):
    return job_service.unassigned_jobs(db)


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: int, db: Session = Depends(get_db)):
    return _get(db, job_id)


@router.post("/jobs", response_model=JobOut, status_code=201)
def create_manual_job(body: ManualJobCreate, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    eff = settings_service.effective(db, ctx.config)
    finished = as_utc(body.finished_at) or utcnow()
    dur = int(body.duration_min * 60)
    job = PrintJob(
        name=body.name,
        source="manual",
        status=body.status,
        progress=100.0 if body.status == "finished" else body.progress,
        finished_at=finished,
        started_at=finished - timedelta(seconds=dur),
        estimated_s=dur,
        duration_s=dur,
        notes=body.notes,
    )
    job.electricity_cost = job_service.electricity_cost(dur, eff)
    db.add(job)
    db.flush()
    for idx, f in enumerate(body.filaments, start=1):
        spool = db.get(Spool, f.spool_id) if f.spool_id else None
        usage = JobFilament(
            filament_index=idx,
            material=f.material or (spool.material if spool else "PLA"),
            color_hex=normalize_hex(f.color_hex or (spool.color_hex if spool else "#FFFFFF")),
            planned_g=f.used_g,
        )
        job.filaments.append(usage)
        db.flush()
        job_service.apply_usage(db, usage, f.spool_id, f.used_g)
    job.needs_assignment = job_service.compute_needs_assignment(job) if body.filaments else False
    db.flush()
    _notify(ctx)
    return job


@router.put("/jobs/{job_id}", response_model=JobOut)
def update_job(job_id: int, body: JobUpdate, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    job = _get(db, job_id)
    data = body.model_dump(exclude_unset=True)
    if "name" in data and data["name"]:
        job.name = data["name"]
    if "notes" in data and data["notes"] is not None:
        job.notes = data["notes"]
    if job.status != "running" and (data.get("status") or data.get("progress") is not None):
        if data.get("status"):
            job.status = data["status"]
        if job.status == "finished":
            job.progress = 100.0
        elif data.get("progress") is not None:
            job.progress = data["progress"]
        # gramajları yeni orana göre yeniden hesapla
        for usage in job.filaments:
            if usage.planned_g:
                job_service.apply_usage(db, usage, usage.spool_id, usage.planned_g * job.fraction)
        job.needs_assignment = job_service.compute_needs_assignment(job)
    db.flush()
    _notify(ctx)
    return job


@router.post("/jobs/{job_id}/complete", response_model=JobOut)
def complete_job(job_id: int, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    """Yarım / takılı kalmış kaydı %100 'Tamamlandı' yapar ve tam gramajı düşer."""
    tracker = ctx.manager.tracker
    with tracker._lock:
        job = _get(db, job_id)
        if job.status == "finished":
            return job
        if job.status == "running" and tracker.active_job_id == job.id:
            if (ctx.manager.state.get("gcode_state") or "").upper() in ("RUNNING", "PAUSE", "PREPARE"):
                raise HTTPException(409, "Yazıcı bu baskıyı hâlâ basıyor; bitince otomatik kapanacak.")
            tracker.reset()
        job_service.mark_completed(db, job, settings_service.effective(db, ctx.config))
        db.flush()
    _notify(ctx)
    return job


@router.post("/jobs/{job_id}/assign", response_model=JobOut)
def assign_job(job_id: int, body: AssignRequest, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    job = _get(db, job_id)
    if job.status == "running":
        raise HTTPException(409, "Devam eden baskı atanamaz; bitmesini bekleyin.")
    for item in body.items:
        if item.spool_id is not None and db.get(Spool, item.spool_id) is None:
            raise HTTPException(404, f"Makara #{item.spool_id} bulunamadı")
    job_service.assign_job(db, job, [i.model_dump() for i in body.items])
    _notify(ctx)
    return job


@router.post("/jobs/{job_id}/filaments/{filament_id}/assign", response_model=JobOut)
def assign_filament(
    job_id: int,
    filament_id: int,
    body: FilamentAssignRequest,
    db: Session = Depends(get_db),
    ctx: AppContext = Depends(get_ctx),
):
    """Tek filament satırını makaraya bağlar: çok renkli baskıda eşleşmeyen rengi tek tıkla atama."""
    with ctx.manager.tracker._lock:
        job = _get(db, job_id)
        usage = next((f for f in job.filaments if f.id == filament_id), None)
        if usage is None:
            raise HTTPException(404, "Filament satırı bulunamadı")
        if body.spool_id is not None:
            spool = db.get(Spool, body.spool_id)
            if spool is None:
                raise HTTPException(404, f"Makara #{body.spool_id} bulunamadı")
            if spool.status == "archived":
                raise HTTPException(409, "Arşivdeki makaraya atanamaz")
        job_service.assign_filament(db, job, usage, body.spool_id, body.used_g)
        db.flush()
    _notify(ctx)
    return job


@router.get("/jobs/{job_id}/suggestions")
def filament_suggestions(job_id: int, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    """Her filament satırı için en uygun makaralar (aynı materyal, en yakın renk önce)."""
    job = _get(db, job_id)
    tol = settings_service.effective(db, ctx.config).match_tolerance
    return {str(f.id): job_service.filament_suggestions(db, f, tol) for f in job.filaments}


@router.delete("/jobs/{job_id}", status_code=204)
def delete_job(job_id: int, refund: bool = False, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    job = _get(db, job_id)
    if job.status == "running" and ctx.manager.tracker.active_job_id == job.id:
        ctx.manager.tracker.reset()
    job_service.delete_job(db, job, refund=refund)
    _notify(ctx)


@router.post("/upload", response_model=JobOut, status_code=201)
async def upload_3mf(file: UploadFile = File(...), ctx: AppContext = Depends(get_ctx)):
    name = file.filename or "yukleme.3mf"
    if not name.lower().endswith(".3mf"):
        raise HTTPException(400, "Sadece .3mf / .gcode.3mf dosyaları yüklenebilir.")
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "Dosya çok büyük (en fazla 200 MB).")
    try:
        parsed = parse_3mf(data, source_name=name)
    except ThreeMFError as exc:
        raise HTTPException(422, str(exc))

    def _save():
        with ctx.session() as s:
            eff = settings_service.effective(s, ctx.config)
            job = job_service.import_parsed_as_finished(
                s, parsed, "upload", ctx.config.thumbnails_dir, eff, file_name=name
            )
            return JobOut.model_validate(job)

    out = await run_in_threadpool(_save)
    _notify(ctx)
    return out


@router.post("/sync/ftps")
async def sync_ftps(ctx: AppContext = Depends(get_ctx)):
    return await run_in_threadpool(ctx.manager.sync_from_printer)
