"""Zaman kuralları: her yerde saat dilimi bilgili UTC; yalnızca gösterim/gruplama yerel saatte.

Yerel saat dilimi: `BAMBU_TIMEZONE` ya da `TZ` ortam değişkeni (IANA adı, ör. "Europe/Berlin"),
yoksa işletim sisteminin saat dilimi. Windows'ta IANA verisi `tzdata` paketinden gelir.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Optional, Tuple

from sqlalchemy import String
from sqlalchemy.types import TypeDecorator


def _zone(name: str) -> Optional[tzinfo]:
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:
        return None


def _system_zone_name() -> str:
    """macOS / Linux: /etc/localtime bağlantısı ya da /etc/timezone. Windows: bulunamaz -> ""."""
    link = Path("/etc/localtime")
    try:
        if link.is_symlink():
            target = str(link.resolve())
            if "zoneinfo/" in target:
                return target.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    try:
        return Path("/etc/timezone").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def detect_local_tz(env=None) -> Tuple[tzinfo, str]:
    """(saat dilimi, IANA adı ya da ""). Ad yoksa sistemin şu anki sabit farkı kullanılır."""
    env = os.environ if env is None else env
    for name in (env.get("BAMBU_TIMEZONE", ""), env.get("TZ", ""), _system_zone_name()):
        name = (name or "").strip().lstrip(":")
        zone = _zone(name) if name else None
        if zone is not None:
            return zone, name
    return datetime.now().astimezone().tzinfo or timezone.utc, ""


LOCAL_TZ, LOCAL_TZ_NAME = detect_local_tz()

UTC_MIN = datetime.min.replace(tzinfo=timezone.utc)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def as_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Saat dilimsiz değer UTC kabul edilir, diğerleri UTC'ye çevrilir."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def to_local(value: datetime) -> datetime:
    return as_utc(value).astimezone(LOCAL_TZ)


def iso_utc(value: Optional[datetime]) -> Optional[str]:
    return as_utc(value).strftime("%Y-%m-%dT%H:%M:%SZ") if value is not None else None


def parse_iso(value: Optional[str]) -> Optional[datetime]:
    return as_utc(datetime.fromisoformat(value.replace("Z", "+00:00"))) if value else None


class UTCDateTime(TypeDecorator):
    """SQLite'ta '2026-12-14T08:10:17Z' olarak saklar, saat dilimli UTC datetime döndürür.

    Sabit genişlikli olduğu için metin sıralaması zaman sıralamasıyla aynıdır.
    """

    impl = String(32)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return iso_utc(value)

    def process_result_value(self, value, dialect):
        return parse_iso(value)
