"""Özet ve grafik istatistikleri."""
from __future__ import annotations

from collections import OrderedDict, defaultdict
from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.context import get_db
from app.models import PrintJob, Spool
from app.timeutil import to_local, utcnow

router = APIRouter(prefix="/api/stats", tags=["stats"])

TR_MONTHS = ["Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara"]


def _done_jobs(db: Session):
    return db.query(PrintJob).filter(PrintJob.status.in_(["finished", "failed"])).all()


@router.get("/summary")
def summary(db: Session = Depends(get_db)):
    jobs = _done_jobs(db)
    total_g = sum(j.total_used_g for j in jobs)
    spools = db.query(Spool).all()
    active = [s for s in spools if s.status == "active"]
    return {
        "total_prints": len(jobs),
        "finished_prints": sum(1 for j in jobs if j.status == "finished"),
        "failed_prints": sum(1 for j in jobs if j.status == "failed"),
        "total_filament_g": round(total_g, 1),
        "total_filament_kg": round(total_g / 1000, 2),
        "total_hours": round(sum(j.duration_s for j in jobs) / 3600, 1),
        "total_cost": round(sum(j.total_cost for j in jobs), 2),
        "filament_cost": round(sum(j.filament_cost for j in jobs), 2),
        "electricity_cost": round(sum(j.electricity_cost for j in jobs), 2),
        "critical_spools": sum(1 for s in active if s.is_critical),
        "active_spools": len(active),
        "stock_g": round(sum(max(0.0, s.remaining_g) for s in active), 1),
        "unassigned": sum(1 for j in jobs if j.needs_assignment),
    }


COST_PERIODS = ("month", "30d", "all")


def period_start(period: str, now=None):
    """Dönemin başlangıcı (UTC, saat dilimli) ya da None (tümü).
    month: yerel saate göre bu ayın 1'i 00:00 · 30d: şimdiden 30 gün önce."""
    now = now or utcnow()
    if period == "30d":
        return now - timedelta(days=30)
    if period == "month":
        local = to_local(now)
        return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return None


@router.get("/cost")
def cost(period: str = "month", db: Session = Depends(get_db)):
    """Ana sayfadaki "Toplam Maliyet" kartı: bu ay (varsayılan), son 30 gün ya da tümü."""
    period = period if period in COST_PERIODS else "month"
    start = period_start(period)
    jobs = [j for j in _done_jobs(db) if start is None or (j.finished_at or j.created_at) >= start]
    return {
        "period": period,
        "since": start.isoformat() if start is not None else None,
        "prints": len(jobs),
        "total_cost": round(sum(j.total_cost for j in jobs), 2),
        "filament_cost": round(sum(j.filament_cost for j in jobs), 2),
        "electricity_cost": round(sum(j.electricity_cost for j in jobs), 2),
        "total_filament_g": round(sum(j.total_used_g for j in jobs), 1),
    }


def _last_months(n: int = 12):
    now = to_local(utcnow())
    y, m = now.year, now.month
    keys = []
    for _ in range(n):
        keys.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(keys))


@router.get("/charts")
def charts(months: int = 12, db: Session = Depends(get_db)):
    months = max(1, min(months, 36))
    jobs = _done_jobs(db)
    keys = _last_months(months)
    grams = OrderedDict((k, 0.0) for k in keys)
    cost = OrderedDict((k, 0.0) for k in keys)
    counts = OrderedDict((k, [0, 0]) for k in keys)
    material = defaultdict(float)
    for j in jobs:
        ts = to_local(j.finished_at or j.created_at)  # ay sınırı yerel saate göre
        k = (ts.year, ts.month)
        for f in j.filaments:
            material[f.material or "Diğer"] += f.used_g
        if k in grams:
            grams[k] += j.total_used_g
            cost[k] += j.total_cost
            counts[k][0 if j.status == "finished" else 1] += 1
    labels = [f"{TR_MONTHS[m - 1]} {str(y)[2:]}" for y, m in keys]
    mat_sorted = sorted(material.items(), key=lambda kv: -kv[1])
    return {
        "labels": labels,
        "month_keys": [f"{y:04d}-{m:02d}" for y, m in keys],  # arayüz ay adlarını kendi dilinde yazar
        "monthly_grams": [round(v, 1) for v in grams.values()],
        "monthly_cost": [round(v, 2) for v in cost.values()],
        "monthly_success": [v[0] for v in counts.values()],
        "monthly_failed": [v[1] for v in counts.values()],
        "material_labels": [k for k, _ in mat_sorted],
        "material_grams": [round(v, 1) for _, v in mat_sorted],
        "success": sum(1 for j in jobs if j.status == "finished"),
        "failed": sum(1 for j in jobs if j.status == "failed"),
    }
