"""Bambu Studio'nun gönderdiği paketin bulunması (dosya yazıcının FTPS alanında yoksa)."""
from __future__ import annotations

import io
import os
import time
import zipfile
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

from app.models import PrintJob
from app.services import studio_cache
from app.services.studio_cache import find_sent_package

START = datetime(2026, 12, 14, 8, 10, 17)
SUBTASK = "SOGUTMA FANI_plate_3"


def _package(root, *, sent=START - timedelta(seconds=15), plate=3, origin="/x/SOGUTMA FANI.3mf",
             obj="SOGUTMA FANI", grams="24.73", gcode=True, session="00_27_01#12799#53", file=".12799.0.3mf"):
    folder = root / "Mon_Dec_14" / session
    (folder / "Metadata").mkdir(parents=True, exist_ok=True)
    if origin:
        (folder / "origin.txt").write_text(origin, encoding="utf-8")
    png = io.BytesIO()
    Image.new("RGB", (8, 8), "#161616").save(png, "PNG")
    path = folder / "Metadata" / file
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Metadata/slice_info.config", f"""<config><plate>
            <metadata key="index" value="{plate}"/><metadata key="prediction" value="5751"/>
            <object identify_id="604" name="{obj}" skipped="false"/>
            <filament id="1" type="PETG" color="#161616" used_m="7.66" used_g="{grams}"/></plate></config>""")
        zf.writestr(f"Metadata/plate_{plate}.png", png.getvalue())
        if gcode:
            zf.writestr(f"Metadata/plate_{plate}.gcode", "G28")
    ts = sent.replace(tzinfo=timezone.utc).timestamp()
    os.utime(path, (ts, ts))
    return path


def test_finds_package_sent_just_before_print(tmp_path):
    path = _package(tmp_path)
    _package(tmp_path, gcode=False, file=".12799.1_config.3mf")  # G-code'suz yardımcı dosya
    assert find_sent_package(SUBTASK, 3, START, tmp_path) == path
    assert find_sent_package("SOĞUTMA FANI", 3, START, tmp_path) == path


@pytest.mark.parametrize("kw", [
    {"plate": 1},                              # başka plaka
    {"origin": "/x/HAVALANDIRMA BORUSU.3mf"},  # başka proje
    {"sent": START + timedelta(minutes=30)},   # baskı başladıktan sonra yeniden gönderilmiş
    {"sent": START - timedelta(days=2)},       # eski
])
def test_unverified_package_is_never_used(tmp_path, kw):
    _package(tmp_path, **kw)
    assert find_sent_package(SUBTASK, 3, START, tmp_path) is None


def test_unsaved_project_matches_by_object_name_and_bad_files_are_skipped(tmp_path):
    path = _package(tmp_path, origin="")
    broken = path.with_name(".1.0.3mf")
    broken.write_bytes(b"zip degil")
    ts = START.replace(tzinfo=timezone.utc).timestamp()
    os.utime(broken, (ts, ts))
    assert find_sent_package(SUBTASK, 3, START, tmp_path) == path
    assert find_sent_package(SUBTASK, 3, START, tmp_path / "yok") is None


def _wait(check):
    for _ in range(100):
        if check():
            return True
        time.sleep(0.02)
    return False


@pytest.mark.parametrize("restarted", [False, True])
def test_real_mode_job_gets_weight_and_preview_from_studio(ctx, tmp_path, monkeypatch, restarted):
    root = tmp_path / "bamboo_model"
    monkeypatch.setattr(studio_cache, "studio_root", lambda: root)
    mgr = ctx.manager
    mgr.mode = "real"
    monkeypatch.setattr(mgr, "_download_active_project", lambda *a: None)  # yazıcıda yok
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    report = {"print": {"gcode_state": "RUNNING", "subtask_name": SUBTASK, "mc_percent": 1,
                        "gcode_file": "/data/Metadata/plate_3.gcode"}}

    def job():
        with ctx.session() as s:
            j = s.query(PrintJob).one()
            return bool(j.thumbnail), [f.planned_g for f in j.filaments], j.estimated_s

    if restarted:
        mgr.ingest(report)
        assert _wait(lambda: mgr._fetched_job_id is not None)
        time.sleep(0.1)
        assert job()[0] is False
        mgr.tracker.reset()
        mgr.tracker._restore()
        mgr._fetched_job_id = None
    _package(root, sent=now - timedelta(seconds=15))
    mgr.ingest(report)
    assert _wait(lambda: job() == (True, [24.73], 5751)), job()
