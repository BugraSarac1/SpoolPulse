"""Projeler: baskı grupları ve maliyet / satış fiyatı hesabı.

Toplam maliyet = filament + elektrik + ek maliyet
  - filament: bağlı baskıların filament maliyeti (makara kg fiyatından, düşülen gramaja göre)
  - elektrik: projede saatlik ücret girilmişse  toplam süre (sa) × ücret,
              girilmemişse baskıların kayıtlı elektrik maliyeti (Ayarlar'daki fiyat ve güçten)
Önerilen satış fiyatı = toplam maliyet × (1 + kâr marjı / 100)
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Iterable, List, Optional

from sqlalchemy.orm import Session

from app.models import PrintJob, Project
from app.timeutil import iso_utc, utcnow


@dataclass
class CostBreakdown:
    job_count: int
    finished_count: int
    failed_count: int
    running_count: int
    total_grams: float
    total_seconds: int
    filament_cost: float
    electricity_cost: float
    extra_cost: float
    total_cost: float
    markup_percent: float
    profit: float
    suggested_price: float

    def as_dict(self) -> dict:
        return asdict(self)


def job_seconds(job: PrintJob) -> int:
    """Gerçek süre; bilinmiyorsa (ör. içe aktarılmış dosya) dilimleyici tahmini."""
    return int(job.duration_s or job.estimated_s or 0)


def compute_costs(jobs: Iterable[PrintJob], electricity_cost_per_hour: Optional[float] = None,
                  extra_cost: float = 0.0, markup_percent: float = 0.0) -> CostBreakdown:
    jobs = list(jobs)
    seconds = sum(job_seconds(j) for j in jobs)
    filament = sum(j.filament_cost for j in jobs)
    if electricity_cost_per_hour is None:
        electricity = sum(j.electricity_cost or 0.0 for j in jobs)
    else:
        electricity = seconds / 3600.0 * max(0.0, electricity_cost_per_hour)
    extra = max(0.0, extra_cost or 0.0)
    total = filament + electricity + extra
    markup = markup_percent or 0.0
    price = total * (1 + markup / 100.0)
    return CostBreakdown(
        job_count=len(jobs),
        finished_count=sum(1 for j in jobs if j.status == "finished"),
        failed_count=sum(1 for j in jobs if j.status == "failed"),
        running_count=sum(1 for j in jobs if j.status == "running"),
        total_grams=round(sum(j.total_used_g for j in jobs), 2),
        total_seconds=seconds,
        filament_cost=round(filament, 2),
        electricity_cost=round(electricity, 2),
        extra_cost=round(extra, 2),
        total_cost=round(total, 2),
        markup_percent=round(markup, 2),
        profit=round(price - total, 2),
        suggested_price=round(price, 2),
    )


def project_costs(project: Project) -> CostBreakdown:
    return compute_costs(project.jobs, project.electricity_cost_per_hour, project.extra_cost, project.markup_percent)


def project_view(project: Project, with_jobs: bool = False) -> dict:
    out = {
        "id": project.id,
        "name": project.name,
        "description": project.description or "",
        "color": project.color or "#3B82F6",
        "electricity_cost_per_hour": project.electricity_cost_per_hour,
        "extra_cost": project.extra_cost or 0.0,
        "markup_percent": project.markup_percent or 0.0,
        "created_at": iso_utc(project.created_at),
        "updated_at": iso_utc(project.updated_at),
        "job_ids": [j.id for j in project.jobs],
        "thumbnails": [j.thumbnail_url for j in project.jobs if j.thumbnail][:4],
        "costs": project_costs(project).as_dict(),
    }
    if with_jobs:
        out["jobs"] = project.jobs
    return out


def add_jobs(session: Session, project: Project, job_ids: Iterable[int]) -> List[int]:
    """Baskıları projeye ekler; zaten bağlı olanlar atlanır. Eklenen ID'leri döndürür.
    Bulunamayan ID'de KeyError (API 404 döner)."""
    wanted = list(dict.fromkeys(int(i) for i in job_ids))
    jobs = {j.id: j for j in session.query(PrintJob).filter(PrintJob.id.in_(wanted)).all()} if wanted else {}
    missing = [i for i in wanted if i not in jobs]
    if missing:
        raise KeyError(missing)
    have = {j.id for j in project.jobs}
    added = [i for i in wanted if i not in have]
    for i in added:
        project.jobs.append(jobs[i])
    if added:
        project.updated_at = utcnow()
    return added


def remove_job(project: Project, job_id: int) -> bool:
    for j in list(project.jobs):
        if j.id == job_id:
            project.jobs.remove(j)
            project.updated_at = utcnow()
            return True
    return False
