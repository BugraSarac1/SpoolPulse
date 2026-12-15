"""ORM modelleri."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import List, Optional

from sqlalchemy import (
    Boolean,
    Column,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.timeutil import UTCDateTime, utcnow

MATERIALS = ["PLA", "PETG", "TPU", "ABS", "ASA", "PA", "Diğer"]
SPOOL_STATUSES = ["active", "empty", "archived"]


class Spool(Base):
    __tablename__ = "spools"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    brand: Mapped[str] = mapped_column(String(80), default="Generic")
    material: Mapped[str] = mapped_column(String(20), default="PLA")
    color_name: Mapped[str] = mapped_column(String(60), default="")
    color_hex: Mapped[str] = mapped_column(String(7), default="#FFFFFF")
    initial_weight_g: Mapped[float] = mapped_column(Float, default=1000.0)
    remaining_g: Mapped[float] = mapped_column(Float, default=1000.0)
    spool_weight_g: Mapped[float] = mapped_column(Float, default=200.0)
    price_per_kg: Mapped[float] = mapped_column(Float, default=0.0)
    critical_threshold_g: Mapped[float] = mapped_column(Float, default=150.0)
    notes: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="active")
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    @property
    def remaining_pct(self) -> float:
        if not self.initial_weight_g:
            return 0.0
        return max(0.0, min(100.0, round(self.remaining_g / self.initial_weight_g * 100, 1)))

    @property
    def is_critical(self) -> bool:
        return self.status == "active" and self.remaining_g <= self.critical_threshold_g

    @property
    def label(self) -> str:
        name = self.color_name or self.color_hex
        return f"{name} {self.material} ({self.brand})"


class PrintJob(Base):
    __tablename__ = "print_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="Adsız Baskı")
    file_name: Mapped[str] = mapped_column(String(300), default="")
    printer_task: Mapped[str] = mapped_column(String(300), default="")  # MQTT subtask_name
    printer_job_id: Mapped[str] = mapped_column(String(64), default="")  # MQTT subtask_id: her baskıda farklı
    file_mtime: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)  # yazıcıdaki .3mf
    plate_index: Mapped[int] = mapped_column(Integer, default=1)
    source: Mapped[str] = mapped_column(String(20), default="printer")
    status: Mapped[str] = mapped_column(String(20), default="running")  # running|finished|failed
    needs_assignment: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    # Son görülen kalan süreye göre bitiş (uygulama kapalıyken biten baskılar için)
    expected_end_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    estimated_s: Mapped[int] = mapped_column(Integer, default=0)
    duration_s: Mapped[int] = mapped_column(Integer, default=0)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    thumbnail: Mapped[str] = mapped_column(String(200), default="")
    electricity_cost: Mapped[float] = mapped_column(Float, default=0.0)
    notes: Mapped[str] = mapped_column(Text, default="")
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # Yazıcının filament -> slot eşlemesi ve baskıda aktif olan tepsiler (JSON). Uygulama baskı
    # sırasında kapanıp açılırsa (ör. elektrik kesintisi) bellekteki eşleme kaybolmasın diye saklanır.
    ams_mapping_json: Mapped[str] = mapped_column(Text, default="", server_default="")
    trays_used_json: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Kaydı ne kapattı: printer (yazıcının FINISH/FAILED raporu) | missed (sonu görülmedi, tahmin)
    # | "" (elle / içe aktarma). "missed" kapanan baskı, yazıcı devam ederse yeniden açılabilir.
    closed_by: Mapped[str] = mapped_column(String(20), default="", server_default="")
    closed_pct: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")  # kapanış anında yazıcının son yüzdesi
    # Bambu Cloud görev kimliği (my/tasks -> id): bulut senkronizasyonunda mükerrer kaydı önler
    cloud_task_id: Mapped[str] = mapped_column(String(64), default="", server_default="")
    # AMS otomatik yedek geçişleri (Auto-Refill): [{"from": [ams, tray], "to": [ams, tray], "pct": 40.0, ...}]
    refills_json: Mapped[str] = mapped_column(Text, default="", server_default="")

    filaments: Mapped[List["JobFilament"]] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
        order_by="JobFilament.filament_index",
        lazy="selectin",
    )
    projects: Mapped[List["Project"]] = relationship(
        secondary="project_jobs", back_populates="jobs", lazy="selectin", order_by="Project.name"
    )

    @property
    def project_ids(self) -> List[int]:
        return [p.id for p in self.projects]

    @property
    def refills(self) -> List[dict]:
        try:
            data = json.loads(self.refills_json or "[]")
        except ValueError:
            return []
        return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []

    @refills.setter
    def refills(self, events: List[dict]) -> None:
        self.refills_json = json.dumps(list(events or [])) if events else ""

    @property
    def auto_refill(self) -> bool:
        """Baskı sırasında AMS boşalan makaradan aynı materyal/renkteki yedeğe geçti mi?"""
        return bool(self.refills) or any(f.refill_from for f in self.filaments)

    @property
    def expected_end(self) -> Optional[datetime]:
        if self.expected_end_at:
            return self.expected_end_at
        if self.started_at and self.estimated_s:
            return self.started_at + timedelta(seconds=self.estimated_s)
        return None

    @property
    def thumbnail_url(self) -> str:
        """Önbellek kırıcı `?v=<baskı ID>` parametreli görsel URL'si (tarayıcı eski görseli göstermesin)."""
        if not self.thumbnail:
            return ""
        return f"/thumbnails/{self.thumbnail}?v={self.id or 0}"

    @property
    def total_used_g(self) -> float:
        return round(sum(f.used_g for f in self.filaments), 2)

    @property
    def filament_cost(self) -> float:
        return round(sum(f.cost for f in self.filaments), 2)

    @property
    def total_cost(self) -> float:
        return round(self.filament_cost + (self.electricity_cost or 0.0), 2)

    @property
    def fraction(self) -> float:
        if self.status == "failed":
            return max(0.0, min(1.0, (self.progress or 0.0) / 100.0))
        return 1.0


class JobFilament(Base):
    __tablename__ = "job_filaments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("print_jobs.id", ondelete="CASCADE"))
    filament_index: Mapped[int] = mapped_column(Integer, default=1)
    material: Mapped[str] = mapped_column(String(20), default="PLA")
    color_hex: Mapped[str] = mapped_column(String(7), default="#FFFFFF")
    planned_g: Mapped[float] = mapped_column(Float, default=0.0)
    planned_m: Mapped[float] = mapped_column(Float, default=0.0)
    used_g: Mapped[float] = mapped_column(Float, default=0.0)
    used_m: Mapped[float] = mapped_column(Float, default=0.0)
    spool_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("spools.id", ondelete="SET NULL"), nullable=True
    )
    spool_label: Mapped[str] = mapped_column(String(200), default="")
    deducted_g: Mapped[float] = mapped_column(Float, default=0.0)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    ams_slot: Mapped[str] = mapped_column(String(20), default="")
    # Makaranın nasıl bulunduğu: ams_mapping (yazıcının eşlemesi, kesin) | tray (aktif slot)
    # | color (materyal + en yakın renk) | manual (kullanıcı) | "" (bilinmiyor / atanmamış)
    match_source: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Auto-Refill: bu satır, `refill_from` slotundaki makara bitince yedek makaradan basılan kısımdır.
    refill_from: Mapped[str] = mapped_column(String(20), default="", server_default="")
    refill_pct: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")

    job: Mapped[PrintJob] = relationship(back_populates="filaments")
    spool: Mapped[Optional[Spool]] = relationship(lazy="joined")

    @property
    def color_name(self) -> str:
        """Rozetlerde gösterilen renk adı: bağlı makaranın adı, yoksa en yakın palet rengi."""
        if self.spool is not None and self.spool.color_name:
            return self.spool.color_name
        from app.services.matcher import nearest_color_name

        return nearest_color_name(self.color_hex or "#FFFFFF")

    @property
    def is_unassigned(self) -> bool:
        """Gramajı olan ama hiçbir makaradan düşülemeyen satır ("Atanmamış")."""
        return self.spool_id is None and (self.used_g > 0 or self.planned_g > 0)

    @property
    def is_external(self) -> bool:
        return self.ams_slot.startswith("Harici")


class AmsSlot(Base):
    __tablename__ = "ams_slots"
    __table_args__ = (UniqueConstraint("ams_id", "tray_id", name="uq_ams_tray"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ams_id: Mapped[int] = mapped_column(Integer)
    tray_id: Mapped[int] = mapped_column(Integer)
    tray_type: Mapped[str] = mapped_column(String(30), default="")
    tray_color: Mapped[str] = mapped_column(String(7), default="")
    spool_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("spools.id", ondelete="SET NULL"), nullable=True
    )
    # empty | matched | manual | choose | nomatch
    match_status: Mapped[str] = mapped_column(String(20), default="empty")
    candidates_json: Mapped[str] = mapped_column(Text, default="[]")
    # Slot boşaldığında (yazıcı yeniden açılırken AMS kısa süre boş bildirebilir) son bağlantı;
    # aynı tür + renk geri gelince elle yapılan seçim kaybolmadan geri yüklenir.
    last_spool_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_tray_type: Mapped[str] = mapped_column(String(30), default="", server_default="")
    last_tray_color: Mapped[str] = mapped_column(String(7), default="", server_default="")
    last_match_status: Mapped[str] = mapped_column(String(20), default="", server_default="")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    spool: Mapped[Optional[Spool]] = relationship(lazy="joined")

    @property
    def candidates(self) -> list:
        try:
            return json.loads(self.candidates_json or "[]")
        except ValueError:
            return []

    @candidates.setter
    def candidates(self, value: list) -> None:
        self.candidates_json = json.dumps(value)

    @property
    def key(self) -> str:
        return f"{self.ams_id}-{self.tray_id}"

    @property
    def label(self) -> str:
        if self.ams_id == 255:
            # Çift nozullu yazıcılarda (X2D/H2D) iki harici makara olabilir.
            return "Harici" if self.tray_id == 0 else f"Harici {self.tray_id + 1}"
        if self.ams_id >= 128:  # AMS HT (tek yuvalı, kimlik 128-135)
            return f"HT{self.ams_id - 127}"
        unit = chr(ord("A") + self.ams_id) if 0 <= self.ams_id < 26 else str(self.ams_id)
        return f"{unit}{self.tray_id + 1}"


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


# Bir baskı birden fazla projede olabilir (ör. "Müşteri Siparişi" + "Figürler").
# Proje ya da baskı silinince yalnızca bağlantı satırı silinir.
project_jobs = Table(
    "project_jobs",
    Base.metadata,
    Column("project_id", ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
    Column("job_id", ForeignKey("print_jobs.id", ondelete="CASCADE"), primary_key=True),
    Column("added_at", UTCDateTime, nullable=True, default=utcnow),
)


class Project(Base):
    """Baskı grubu: maliyet, ek giderler ve kâr marjıyla satış fiyatı hesabı."""

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    color: Mapped[str] = mapped_column(String(7), default="#3B82F6", server_default="#3B82F6")
    # None: baskıların kendi elektrik maliyeti (genel ayardan); değer: saatlik elektrik maliyeti
    electricity_cost_per_hour: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    extra_cost: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    markup_percent: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    jobs: Mapped[List[PrintJob]] = relationship(
        secondary=project_jobs, back_populates="projects", lazy="selectin",
        order_by=lambda: (PrintJob.finished_at.desc(), PrintJob.id.desc()),
    )
