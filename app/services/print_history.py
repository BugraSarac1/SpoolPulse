"""'Bu baskı zaten kayıtlı mı?' kararı.

Aynı dosya defalarca basılabildiği için ad tek başına yeterli değildir:
- MQTT: yazıcının her baskıya verdiği kimlik (`subtask_id`),
- FTPS: dosya adı + değişiklik zamanı (mtime) ikilisi kullanılır.
Yazıcı dosyayı baskıdan hemen önce yazar; yani mtime baskının *başlangıcına* yakındır.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Optional, Set

from sqlalchemy.orm import Session

from app.models import PrintJob
from app.services import settings_service
from app.services.ftps_client import RemoteFile, _is_plate_gcode, _stem, _without_plate_suffix, normalize_name
from app.timeutil import as_utc, iso_utc, parse_iso, utcnow

MTIME_TOLERANCE = timedelta(minutes=2)  # FAT zaman çözünürlüğü + kopyalama süresi
START_SLACK = timedelta(minutes=10)  # dosyanın yazılması ile RUNNING görülmesi arasındaki pay
DELETED_KEY = "deleted_prints"
AUTO_SINCE_KEY = "ftps_auto_since"
MAX_DELETED = 200


def _key(name: str) -> str:
    return normalize_name(name) or _stem(name).lower()


@dataclass
class RecordedPrint:
    keys: Set[str]
    printer_job_id: str = ""
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    file_mtime: Optional[datetime] = None
    source: str = ""
    job_id: Optional[int] = None
    cloud_task_id: str = ""
    status: str = ""

    @classmethod
    def from_job(cls, job: PrintJob) -> "RecordedPrint":
        keys: Set[str] = set()
        if job.file_name and not _is_plate_gcode(job.file_name):
            keys.add(_key(job.file_name))
        if job.printer_task and not _is_plate_gcode(job.printer_task):
            bare = _without_plate_suffix(job.printer_task)
            keys |= {_key(job.printer_task), _key(bare), _key(f"{bare}_plate_{job.plate_index or 1}")}
        return cls(keys - {""}, job.printer_job_id or "", job.started_at, job.finished_at, job.file_mtime,
                   job.source, job.id, job.cloud_task_id or "", job.status)

    def covers(self, name: str, mtime: Optional[datetime]) -> bool:
        """Ad + mtime ikilisi bu kayda mı ait?"""
        if self.source == "cloud" and mtime is not None and self.started_at is not None:
            # Bulut görevinin adı SD karttaki dosya adından farklı olabilir; dosya baskıdan hemen önce
            # yazıldığı için zamanı bu baskının aralığındaysa aynı baskıdır.
            m = as_utc(mtime)
            if self.started_at - START_SLACK <= m <= (self.finished_at or self.started_at):
                return True
        if _key(name) not in self.keys:
            return False
        mtime = as_utc(mtime)
        if mtime is None:
            return True  # zaman bilinmiyor: yinelenen kayıt açma
        if self.file_mtime is not None:
            return abs(self.file_mtime - mtime) <= MTIME_TOLERANCE
        # mtime'ı saklanmamış kayıt: dosya baskı başladığında zaten oradaysa o baskının dosyasıdır,
        # daha sonra yazılmışsa yeni bir baskıdır. (Eski FTPS/yükleme kayıtlarında bitiş = mtime'dı.)
        if self.source in ("ftps", "upload"):
            limit = (self.finished_at or self.started_at, MTIME_TOLERANCE)
        else:
            limit = (self.started_at or self.finished_at, START_SLACK)
        return limit[0] is None or mtime <= limit[0] + limit[1]


def recorded_prints(session: Session, include_deleted: bool = False) -> List[RecordedPrint]:
    out = [RecordedPrint.from_job(j) for j in session.query(PrintJob).filter(PrintJob.is_sample.is_(False)).all()]
    if include_deleted:
        for d in _load_deleted(session):
            out.append(RecordedPrint(
                set(d.get("keys") or []), d.get("id") or "", parse_iso(d.get("started_at")),
                parse_iso(d.get("finished_at")), parse_iso(d.get("file_mtime")), d.get("source") or "",
                cloud_task_id=d.get("cloud") or "",
            ))
    return out


def is_file_recorded(records: List[RecordedPrint], f: RemoteFile) -> bool:
    return any(r.covers(f.name, f.modified) for r in records)


def find_cloud_record(records: List[RecordedPrint], task_id: str, title: str,
                      start: Optional[datetime], end: Optional[datetime]) -> Optional[RecordedPrint]:
    """Bu Bambu Cloud görevi zaten kayıtlı mı (silinenler dahil)? Eşleşen kaydı döndürür.

    1) Aynı bulut görev kimliği, 2) zaman aralıkları çakışıyor (yazıcı aynı anda iki baskı yapamaz;
    yerel ağda MQTT ile izlenmiş baskı da böyle bulunur), 3) aynı ad + başlangıçlar START_SLACK içinde.
    """
    from app.services.bambu_cloud import tasks_overlap

    for r in records:
        if task_id and r.cloud_task_id == task_id:
            return r
    start, end = as_utc(start), as_utc(end)
    key = _key(title) if title else ""
    now = utcnow()
    for r in records:
        if r.started_at is None or start is None:
            continue
        r_end = r.finished_at or (now if r.status == "running" else r.started_at)
        if tasks_overlap((r.started_at, r_end), (start, end)):
            return r
        if key and key in r.keys and abs(r.started_at - start) <= START_SLACK:
            return r
    return None


# ------------------------------------------------------------------ silinenler


def _load_deleted(session: Session) -> List[dict]:
    try:
        return list(json.loads(settings_service.get_value(session, DELETED_KEY) or "[]"))
    except ValueError:
        return []


def remember_deleted(session: Session, job: PrintJob) -> None:
    """Kullanıcının sildiği baskıyı otomatik senkronizasyon geri getirmesin (ve tekrar gramaj düşmesin)."""
    rec = RecordedPrint.from_job(job)
    if job.is_sample or not (rec.keys or rec.printer_job_id or rec.cloud_task_id):
        return
    items = _load_deleted(session) + [{
        "keys": sorted(rec.keys), "id": rec.printer_job_id, "started_at": iso_utc(rec.started_at),
        "finished_at": iso_utc(rec.finished_at), "file_mtime": iso_utc(rec.file_mtime), "source": rec.source,
        "cloud": rec.cloud_task_id,
    }]
    settings_service.set_value(session, DELETED_KEY, json.dumps(items[-MAX_DELETED:]))


# ------------------------------------------------------------------ otomatik senkronizasyon penceresi


def auto_sync_since(session: Session) -> datetime:
    """Otomatik senkronizasyon yalnızca takip başladıktan sonraki dosyalara bakar.

    SD karttaki aylar öncesinin dosyaları kendiliğinden 'baskı' sayılıp güncel makaralardan düşülmemeli;
    onlar yalnızca elle senkronizasyonla alınır.
    """
    stored = parse_iso(settings_service.get_value(session, AUTO_SINCE_KEY))
    if stored is not None:
        return stored
    first = (
        session.query(PrintJob.started_at)
        .filter(PrintJob.source == "printer", PrintJob.is_sample.is_(False), PrintJob.started_at.isnot(None))
        .order_by(PrintJob.started_at)
        .first()
    )
    since = (first[0] - START_SLACK) if first else utcnow()
    settings_service.set_value(session, AUTO_SINCE_KEY, iso_utc(since))
    return since
