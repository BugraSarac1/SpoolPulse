"""Bambu Studio'nun yazıcıya gönderdiği paketi bu bilgisayardan okur.

Bazı yazıcılar Studio'dan gelen baskıyı dahili belleğe (`/data/Metadata/plate_N.gcode`) yazar;
bu alan FTPS'ten görünmez. Studio ise gönderdiği dilimlenmiş paketi geçici klasöründe tutar:

    <tmp>/bamboo_model/<gün>/<saat>#<pid>#<n>/origin.txt             -> projenin yolu
    <tmp>/bamboo_model/<gün>/<saat>#<pid>#<n>/Metadata/.<pid>.0.3mf  -> gönderilen paket

Paket her gönderimde üzerine yazılır. Bu yüzden ancak plaka, proje adı **ve** zaman
tutuyorsa kullanılır; aksi halde None döner. Dosyalar yalnızca okunur.
"""
from __future__ import annotations

import logging
import re
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Set

from app.services.ftps_client import _without_plate_suffix, normalize_name
from app.timeutil import as_utc

log = logging.getLogger(__name__)

MAX_AGE = timedelta(hours=12)  # gönderim -> baskı başlangıcı
CLOCK_SLACK = timedelta(minutes=1)


def studio_root() -> Path:
    return Path(tempfile.gettempdir()) / "bamboo_model"


def package_time(path: Path) -> datetime:
    """Paketin yazıcıya gönderildiği an (UTC)."""
    return datetime.fromtimestamp(int(path.stat().st_mtime), timezone.utc)


def _key(name: str) -> str:
    # Tamamı ASCII dışı adlar (örn. Çince) normalize edilince boş kalır; ham adı kullan.
    bare = _without_plate_suffix(name)
    return normalize_name(bare) or bare.lower()


def _project_keys(package: Path, zf: zipfile.ZipFile) -> Set[str]:
    """Paketin ait olduğu proje adı; kaydedilmemiş projede plakadaki nesne adları."""
    names = []
    try:
        names.append((package.parent.parent / "origin.txt").read_text(encoding="utf-8").strip())
    except (OSError, UnicodeDecodeError):
        pass
    if not any(names):
        info = zf.read("Metadata/slice_info.config").decode("utf-8", "replace")
        names = re.findall(r'<object\b[^>]*\bname="([^"]+)"', info)
    return {_key(n) for n in names} - {""}


def find_sent_package(
    subtask_name: str, plate: Optional[int], started_at: datetime, root: Optional[Path] = None
) -> Optional[Path]:
    """`started_at` (UTC) anında başlayan baskının Studio paketini bulur; emin değilse None."""
    wanted = _key(subtask_name or "")
    if not wanted or not plate:
        return None
    started_at = as_utc(started_at)
    candidates = []
    for path in (root or studio_root()).glob("*/*/Metadata/.*.3mf"):
        try:
            modified = package_time(path)
        except OSError:
            continue
        if started_at - MAX_AGE <= modified <= started_at + CLOCK_SLACK:
            candidates.append((modified, path))
    for _, path in sorted(candidates, reverse=True):
        try:
            with zipfile.ZipFile(path) as zf:
                if f"Metadata/plate_{plate}.gcode" in zf.namelist() and wanted in _project_keys(path, zf):
                    return path
        except (OSError, KeyError, zipfile.BadZipFile):
            continue
    return None
