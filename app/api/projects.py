"""Projeler: baskı grupları, maliyet ve önerilen satış fiyatı."""
from __future__ import annotations

from typing import List

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.context import AppContext, get_ctx, get_db
from app.models import Project
from app.schemas import JobOut, ProjectCreate, ProjectJobsAdd, ProjectUpdate
from app.services import projects as project_service
from app.timeutil import utcnow

router = APIRouter(prefix="/api/projects", tags=["projects"])

DEFAULT_COLOR = "#3B82F6"


def _get(db: Session, project_id: int) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Proje bulunamadı")
    return project


def _out(project: Project, with_jobs: bool = False) -> dict:
    view = project_service.project_view(project, with_jobs=with_jobs)
    if with_jobs:
        view["jobs"] = [JobOut.model_validate(j).model_dump(mode="json") for j in view["jobs"]]
    return view


def _notify(ctx: AppContext) -> None:
    ctx.bus.publish("projects_changed")
    ctx.bus.publish("jobs_changed")


def _add(db: Session, project: Project, job_ids: List[int]) -> List[int]:
    try:
        return project_service.add_jobs(db, project, job_ids)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Baskı bulunamadı: {', '.join(map(str, exc.args[0]))}")


@router.get("")
def list_projects(db: Session = Depends(get_db)):
    projects = db.query(Project).order_by(Project.updated_at.desc(), Project.id.desc()).all()
    return [_out(p) for p in projects]


@router.post("", status_code=201)
def create_project(body: ProjectCreate, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    project = Project(
        name=body.name,
        description=(body.description or "").strip(),
        color=(body.color or DEFAULT_COLOR).upper(),
        electricity_cost_per_hour=body.electricity_cost_per_hour,
        extra_cost=body.extra_cost or 0.0,
        markup_percent=body.markup_percent or 0.0,
    )
    db.add(project)
    db.flush()
    if body.job_ids:
        _add(db, project, body.job_ids)
    db.flush()
    _notify(ctx)
    return _out(project, with_jobs=True)


@router.get("/{project_id}")
def get_project(project_id: int, db: Session = Depends(get_db)):
    return _out(_get(db, project_id), with_jobs=True)


@router.put("/{project_id}")
def update_project(project_id: int, body: ProjectUpdate, db: Session = Depends(get_db),
                   ctx: AppContext = Depends(get_ctx)):
    project = _get(db, project_id)
    data = body.model_dump(exclude_unset=True)
    if "name" in data and data["name"] is not None:
        name = data["name"].strip()
        if not name:
            raise HTTPException(status_code=422, detail="Proje adı boş olamaz.")
        project.name = name
    if data.get("description") is not None:
        project.description = data["description"].strip()
    if data.get("color"):
        project.color = data["color"].upper()
    if data.get("clear_electricity_rate"):
        project.electricity_cost_per_hour = None
    elif data.get("electricity_cost_per_hour") is not None:
        project.electricity_cost_per_hour = data["electricity_cost_per_hour"]
    if data.get("extra_cost") is not None:
        project.extra_cost = data["extra_cost"]
    if data.get("markup_percent") is not None:
        project.markup_percent = data["markup_percent"]
    project.updated_at = utcnow()
    db.flush()
    _notify(ctx)
    return _out(project, with_jobs=True)


@router.delete("/{project_id}", status_code=204)
def delete_project(project_id: int, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    """Projeyi siler; baskılar ve gramaj kayıtları olduğu gibi kalır."""
    project = _get(db, project_id)
    project.jobs.clear()
    db.delete(project)
    db.flush()
    _notify(ctx)


@router.post("/{project_id}/jobs")
def add_project_jobs(project_id: int, body: ProjectJobsAdd, db: Session = Depends(get_db),
                     ctx: AppContext = Depends(get_ctx)):
    project = _get(db, project_id)
    added = _add(db, project, body.job_ids)
    db.flush()
    _notify(ctx)
    return {"added": added, "project": _out(project, with_jobs=True)}


@router.delete("/{project_id}/jobs/{job_id}")
def remove_project_job(project_id: int, job_id: int, db: Session = Depends(get_db),
                       ctx: AppContext = Depends(get_ctx)):
    project = _get(db, project_id)
    if not project_service.remove_job(project, job_id):
        raise HTTPException(status_code=404, detail="Baskı bu projede değil")
    db.flush()
    _notify(ctx)
    return _out(project, with_jobs=True)
