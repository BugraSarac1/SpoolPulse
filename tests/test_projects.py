"""Projects: cost maths, API, migration safety and the dashboard cost period."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import inspect, text

from app.database import init_db, make_engine, make_session_factory, session_scope
from app.models import JobFilament, PrintJob, Project, Spool
from app.api.stats import period_start
from app.services import projects as project_service
from app.timeutil import LOCAL_TZ, utcnow


def add_job(ctx, name="Parça", grams=100.0, cost=50.0, electricity=5.0, seconds=7200, status="finished",
            finished_at=None, estimated_s=0):
    with ctx.session() as s:
        job = PrintJob(name=name, status=status, duration_s=seconds, estimated_s=estimated_s,
                       electricity_cost=electricity, started_at=utcnow() - timedelta(seconds=seconds or 60),
                       finished_at=finished_at if finished_at is not None else (utcnow() if status != "running" else None))
        job.filaments.append(JobFilament(filament_index=1, material="PLA", color_hex="#FF0000",
                                         planned_g=grams, used_g=grams, deducted_g=grams, cost=cost))
        s.add(job)
        s.flush()
        return job.id


# ------------------------------------------------------------------ cost maths


def _jobs(ctx, ids):
    s = ctx.session_factory()
    return s, [s.get(PrintJob, i) for i in ids]


def test_costs_use_print_electricity_by_default(ctx):
    ids = [add_job(ctx, grams=120, cost=60, electricity=4, seconds=3600),
           add_job(ctx, grams=30.5, cost=15.25, electricity=1.5, seconds=1800)]
    s, jobs = _jobs(ctx, ids)
    c = project_service.compute_costs(jobs)
    assert (c.job_count, c.total_grams, c.total_seconds) == (2, 150.5, 5400)
    assert (c.filament_cost, c.electricity_cost, c.extra_cost) == (75.25, 5.5, 0.0)
    assert c.total_cost == 80.75 and c.suggested_price == 80.75 and c.profit == 0.0
    s.close()


def test_hourly_rate_extra_cost_and_markup(ctx):
    ids = [add_job(ctx, cost=40, electricity=99, seconds=5400), add_job(ctx, cost=10, electricity=99, seconds=1800)]
    s, jobs = _jobs(ctx, ids)
    c = project_service.compute_costs(jobs, electricity_cost_per_hour=3.0, extra_cost=12.5, markup_percent=40)
    # 2 h × 3 = 6 electricity (the prints' own 99 + 99 are ignored)
    assert c.electricity_cost == 6.0
    assert c.total_cost == 40 + 10 + 6 + 12.5 == 68.5
    assert c.suggested_price == round(68.5 * 1.4, 2) == 95.9
    assert c.profit == round(95.9 - 68.5, 2)
    zero = project_service.compute_costs(jobs, electricity_cost_per_hour=0.0)
    assert zero.electricity_cost == 0.0
    s.close()


def test_estimated_time_is_used_when_duration_unknown(ctx):
    i = add_job(ctx, seconds=0, estimated_s=2700)
    s, jobs = _jobs(ctx, [i])
    assert project_service.compute_costs(jobs, electricity_cost_per_hour=4).electricity_cost == 3.0
    s.close()


def test_status_counts_and_negative_markup(ctx):
    ids = [add_job(ctx), add_job(ctx, status="failed"), add_job(ctx, status="running", cost=0, electricity=0)]
    s, jobs = _jobs(ctx, ids)
    c = project_service.compute_costs(jobs, markup_percent=-10)
    assert (c.finished_count, c.failed_count, c.running_count) == (1, 1, 1)
    assert c.suggested_price == round(c.total_cost * 0.9, 2) and c.profit < 0
    s.close()


# ------------------------------------------------------------------ API


def test_project_crud_and_costs(client):
    ctx = client.app.state.ctx
    a = add_job(ctx, name="Ejderha", grams=200, cost=100, electricity=6, seconds=3 * 3600)
    b = add_job(ctx, name="Kale", grams=50, cost=20, electricity=2, seconds=3600)

    r = client.post("/api/projects", json={"name": "  Figürler ", "description": "Raf", "color": "#ff0000",
                                           "job_ids": [a, b], "extra_cost": 10, "markup_percent": 50})
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["name"] == "Figürler" and p["color"] == "#FF0000" and sorted(p["job_ids"]) == sorted([a, b])
    costs = p["costs"]
    assert costs["total_grams"] == 250 and costs["total_seconds"] == 4 * 3600
    assert (costs["filament_cost"], costs["electricity_cost"], costs["extra_cost"]) == (120, 8, 10)
    assert costs["total_cost"] == 138 and costs["suggested_price"] == 207 and costs["profit"] == 69
    assert {j["id"] for j in p["jobs"]} == {a, b}

    # hourly electricity override, then back to the global setting
    pid = p["id"]
    p = client.put(f"/api/projects/{pid}", json={"electricity_cost_per_hour": 2.5}).json()
    assert p["electricity_cost_per_hour"] == 2.5 and p["costs"]["electricity_cost"] == 10
    p = client.put(f"/api/projects/{pid}", json={"clear_electricity_rate": True, "markup_percent": 0}).json()
    assert p["electricity_cost_per_hour"] is None and p["costs"]["electricity_cost"] == 8
    assert p["costs"]["suggested_price"] == p["costs"]["total_cost"]

    lst = client.get("/api/projects").json()
    assert [x["id"] for x in lst] == [pid] and "jobs" not in lst[0]

    # jobs know their projects
    jobs = {j["id"]: j for j in client.get("/api/jobs").json()}
    assert jobs[a]["project_ids"] == [pid]


def test_add_and_remove_jobs(client):
    ctx = client.app.state.ctx
    a, b, c = add_job(ctx), add_job(ctx), add_job(ctx)
    pid = client.post("/api/projects", json={"name": "Müşteri Siparişi", "job_ids": [a]}).json()["id"]

    r = client.post(f"/api/projects/{pid}/jobs", json={"job_ids": [a, b, b, c]})
    assert r.status_code == 200 and r.json()["added"] == [b, c]
    assert r.json()["project"]["costs"]["job_count"] == 3
    assert client.post(f"/api/projects/{pid}/jobs", json={"job_ids": [999999]}).status_code == 404
    assert client.post(f"/api/projects/{pid}/jobs", json={"job_ids": []}).status_code == 422

    r = client.delete(f"/api/projects/{pid}/jobs/{b}")
    assert r.status_code == 200 and sorted(r.json()["job_ids"]) == sorted([a, c])
    assert client.delete(f"/api/projects/{pid}/jobs/{b}").status_code == 404

    # one print can be in two projects
    other = client.post("/api/projects", json={"name": "Masa Düzenleyici", "job_ids": [a]}).json()["id"]
    assert sorted(client.get(f"/api/jobs/{a}").json()["project_ids"]) == sorted([pid, other])


def test_deleting_project_keeps_prints_and_deleting_print_unlinks(client):
    ctx = client.app.state.ctx
    a, b = add_job(ctx), add_job(ctx)
    pid = client.post("/api/projects", json={"name": "P", "job_ids": [a, b]}).json()["id"]

    assert client.delete(f"/api/jobs/{b}").status_code == 204
    assert client.get(f"/api/projects/{pid}").json()["job_ids"] == [a]

    assert client.delete(f"/api/projects/{pid}").status_code == 204
    assert client.get(f"/api/projects/{pid}").status_code == 404
    assert client.get(f"/api/jobs/{a}").status_code == 200
    with ctx.session() as s:
        assert s.execute(text("SELECT COUNT(*) FROM project_jobs")).scalar() == 0


def test_project_validation(client):
    assert client.post("/api/projects", json={"name": "   "}).status_code == 422
    assert client.post("/api/projects", json={"name": "x", "color": "red"}).status_code == 422
    assert client.post("/api/projects", json={"name": "x", "extra_cost": -1}).status_code == 422
    assert client.post("/api/projects", json={"name": "x", "job_ids": [424242]}).status_code == 404
    assert client.get("/api/projects/424242").status_code == 404
    pid = client.post("/api/projects", json={"name": "x"}).json()["id"]
    assert client.put(f"/api/projects/{pid}", json={"name": "  "}).status_code == 422


def test_json_backup_includes_projects(client):
    ctx = client.app.state.ctx
    a = add_job(ctx)
    pid = client.post("/api/projects", json={"name": "Yedek", "job_ids": [a]}).json()["id"]
    data = client.get("/api/backup/json").json()
    assert [p["name"] for p in data["projects"]] == ["Yedek"]
    assert data["project_jobs"] == [{"project_id": pid, "job_id": a}]


# ------------------------------------------------------------------ migration safety


def test_migration_adds_project_tables_without_touching_existing_rows(tmp_path):
    db = tmp_path / "legacy.db"
    engine = make_engine(db)
    init_db(engine)
    # simulate a database from before projects existed
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE project_jobs")
        conn.exec_driver_sql("DROP TABLE projects")
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        s.add(Spool(brand="Eski", material="PLA", remaining_g=732.0, price_per_kg=700))
        job = PrintJob(name="Eski Baskı", status="finished", duration_s=600)
        job.filaments.append(JobFilament(used_g=12.5, cost=8.75))
        s.add(job)
    assert "projects" not in inspect(engine).get_table_names()

    init_db(engine)  # what the app runs on start-up
    init_db(engine)  # and again: idempotent

    names = inspect(engine).get_table_names()
    assert {"projects", "project_jobs"} <= set(names)
    with session_scope(factory) as s:
        sp = s.query(Spool).one()
        assert (sp.brand, sp.remaining_g) == ("Eski", 732.0)
        j = s.query(PrintJob).one()
        assert (j.name, j.total_used_g, j.filament_cost, j.projects) == ("Eski Baskı", 12.5, 8.75, [])
        p = Project(name="Yeni")
        p.jobs.append(j)
        s.add(p)
    with session_scope(factory) as s:
        assert s.query(Project).one().jobs[0].name == "Eski Baskı"
    engine.dispose()


# ------------------------------------------------------------------ dashboard cost period


def test_period_start_boundaries():
    now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
    month = period_start("month", now)
    local = now.astimezone(LOCAL_TZ)
    assert month.astimezone(LOCAL_TZ).replace(tzinfo=None) == local.replace(day=1, hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    assert period_start("30d", now) == now - timedelta(days=30)
    assert period_start("all", now) is None


def test_cost_endpoint_periods(client):
    ctx = client.app.state.ctx
    now = utcnow()
    add_job(ctx, cost=10, electricity=1, finished_at=now - timedelta(minutes=5))
    add_job(ctx, cost=20, electricity=2, finished_at=now - timedelta(days=20))
    add_job(ctx, cost=40, electricity=4, finished_at=now - timedelta(days=45))
    add_job(ctx, cost=999, electricity=0, status="running")  # running prints never count

    def expected(period):
        start = period_start(period)
        total = 0.0
        for cost, el, ago in ((10, 1, timedelta(minutes=5)), (20, 2, timedelta(days=20)), (40, 4, timedelta(days=45))):
            if start is None or now - ago >= start:
                total += cost + el
        return round(total, 2)

    for period in ("month", "30d", "all"):
        r = client.get(f"/api/stats/cost?period={period}").json()
        assert r["period"] == period and r["total_cost"] == expected(period)
    assert client.get("/api/stats/cost").json()["period"] == "month"
    assert client.get("/api/stats/cost?period=bogus").json()["period"] == "month"
    assert client.get("/api/stats/cost?period=30d").json()["total_cost"] == 33
    assert client.get("/api/stats/cost?period=all").json()["prints"] == 3
