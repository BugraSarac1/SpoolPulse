"""Pydantic v2 istek / yanıt şemaları."""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models import MATERIALS, SPOOL_STATUSES
from app.services.threemf_parser import normalize_hex


def norm_material(v: str) -> str:
    for m in MATERIALS:
        if m.lower() == (v or "").strip().lower():
            return m
    raise ValueError(f"Materyal şunlardan biri olmalı: {', '.join(MATERIALS)}")


def norm_spool_status(v: str) -> str:
    if v not in SPOOL_STATUSES:
        raise ValueError("Durum active / empty / archived olmalı")
    return v


class SpoolBase(BaseModel):
    brand: str = Field("Generic", max_length=80)
    material: str = "PLA"
    color_name: str = Field("", max_length=60)
    color_hex: str = "#FFFFFF"
    initial_weight_g: float = Field(1000.0, gt=0, le=20000)
    remaining_g: Optional[float] = Field(None, ge=0, le=20000)
    spool_weight_g: float = Field(200.0, ge=0, le=5000)
    price_per_kg: float = Field(0.0, ge=0)
    critical_threshold_g: float = Field(150.0, ge=0)
    notes: str = ""
    status: str = "active"

    @field_validator("material")
    @classmethod
    def _material(cls, v: str) -> str:
        return norm_material(v)

    @field_validator("status")
    @classmethod
    def _status(cls, v: str) -> str:
        return norm_spool_status(v)

    @field_validator("color_hex")
    @classmethod
    def _hex(cls, v: str) -> str:
        return normalize_hex(v)


class SpoolCreate(SpoolBase):
    pass


class SpoolUpdate(BaseModel):
    brand: Optional[str] = None
    material: Optional[str] = None
    color_name: Optional[str] = None
    color_hex: Optional[str] = None
    initial_weight_g: Optional[float] = Field(None, gt=0, le=20000)
    remaining_g: Optional[float] = Field(None, ge=0, le=20000)
    spool_weight_g: Optional[float] = Field(None, ge=0)
    price_per_kg: Optional[float] = Field(None, ge=0)
    critical_threshold_g: Optional[float] = Field(None, ge=0)
    notes: Optional[str] = None
    status: Optional[str] = None

    @field_validator("material")
    @classmethod
    def _material(cls, v):
        return norm_material(v) if v is not None else v

    @field_validator("status")
    @classmethod
    def _status(cls, v):
        return norm_spool_status(v) if v is not None else v

    @field_validator("color_hex")
    @classmethod
    def _hex(cls, v):
        return normalize_hex(v) if v is not None else v


class SpoolOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    brand: str
    material: str
    color_name: str
    color_hex: str
    initial_weight_g: float
    remaining_g: float
    spool_weight_g: float
    price_per_kg: float
    critical_threshold_g: float
    notes: str
    status: str
    is_sample: bool
    remaining_pct: float
    is_critical: bool
    label: str
    created_at: datetime
    updated_at: datetime


class FilamentAssignRequest(BaseModel):
    """Tek bir filament satırını makaraya bağlar (tek tık atama)."""

    spool_id: Optional[int] = None
    used_g: Optional[float] = Field(None, ge=0, le=20000)


class AdjustRequest(BaseModel):
    delta_g: float = Field(..., ge=-20000, le=20000)


class SlotAssignRequest(BaseModel):
    spool_id: Optional[int] = None


class JobFilamentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    filament_index: int
    material: str
    color_hex: str
    planned_g: float
    planned_m: float
    used_g: float
    used_m: float
    spool_id: Optional[int]
    spool_label: str
    deducted_g: float
    cost: float
    ams_slot: str
    match_source: str = ""
    refill_from: str = ""
    refill_pct: float = 0.0
    color_name: str = ""
    is_unassigned: bool = False
    is_external: bool = False


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    file_name: str
    plate_index: int
    source: str
    status: str
    needs_assignment: bool
    started_at: Optional[datetime]
    finished_at: Optional[datetime]
    estimated_s: int
    duration_s: int
    progress: float
    thumbnail: str
    thumbnail_url: str = ""
    electricity_cost: float
    filament_cost: float
    total_cost: float
    total_used_g: float
    notes: str
    is_sample: bool
    filaments: List[JobFilamentOut]
    project_ids: List[int] = []
    auto_refill: bool = False
    refills: List[dict] = []


class AssignItem(BaseModel):
    id: Optional[int] = None
    spool_id: Optional[int] = None
    used_g: Optional[float] = Field(None, ge=0, le=20000)
    material: Optional[str] = None
    color_hex: Optional[str] = None


class AssignRequest(BaseModel):
    items: List[AssignItem]


class ManualFilament(BaseModel):
    spool_id: Optional[int] = None
    used_g: float = Field(..., ge=0, le=20000)
    material: Optional[str] = None
    color_hex: Optional[str] = None


class ManualJobCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    status: str = "finished"
    progress: float = Field(100.0, ge=0, le=100)
    duration_min: float = Field(0, ge=0, le=100000)
    finished_at: Optional[datetime] = None
    notes: str = ""
    filaments: List[ManualFilament] = []

    @field_validator("status")
    @classmethod
    def _status(cls, v: str) -> str:
        if v not in ("finished", "failed"):
            raise ValueError("Durum finished veya failed olmalı")
        return v


class JobUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    notes: Optional[str] = None
    status: Optional[str] = None
    progress: Optional[float] = Field(None, ge=0, le=100)

    @field_validator("status")
    @classmethod
    def _status(cls, v):
        if v is not None and v not in ("finished", "failed"):
            raise ValueError("Durum finished veya failed olmalı")
        return v


class SettingsUpdate(BaseModel):
    printer_ip: Optional[str] = None
    printer_serial: Optional[str] = None
    access_code: Optional[str] = None
    simulation_mode: Optional[bool] = None
    electricity_price: Optional[float] = Field(None, ge=0, le=1000)
    printer_power_w: Optional[float] = Field(None, ge=0, le=5000)
    match_tolerance: Optional[float] = Field(None, ge=1, le=100)
    default_critical_g: Optional[float] = Field(None, ge=0, le=5000)
    printer_model: Optional[str] = Field(None, max_length=40)  # "" = otomatik
    currency: Optional[str] = Field(None, max_length=3, pattern=r"^[A-Za-z]{0,3}$")
    # Referans konut tarifesini düzelt: {"TRY": 4.9}; değer null ise varsayılana döner
    reference_tariffs: Optional[Dict[str, Optional[float]]] = None
    onboarding_done: Optional[bool] = None


class CloudDeviceSelect(BaseModel):
    serial: str = Field(..., min_length=3, max_length=40)


class CloudLoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=200)
    password: str = Field(..., min_length=1, max_length=200)


class CloudVerifyRequest(BaseModel):
    code: str = Field(..., min_length=4, max_length=12)


class ConnectionTestRequest(BaseModel):
    printer_ip: Optional[str] = None
    printer_serial: Optional[str] = None
    access_code: Optional[str] = None


class SimAmsChange(BaseModel):
    slot: Optional[int] = Field(None, ge=0, le=4)  # 0-3: AMS A1-A4, 4: harici makara
    tray_type: Optional[str] = None
    color: Optional[str] = None


# ---------------------------------------------------------------- projeler

HEX_COLOR = r"^#[0-9A-Fa-f]{6}$"


class ProjectBase(BaseModel):
    description: Optional[str] = Field(None, max_length=2000)
    color: Optional[str] = Field(None, pattern=HEX_COLOR)
    # None / boş: baskıların kendi elektrik maliyeti kullanılır
    electricity_cost_per_hour: Optional[float] = Field(None, ge=0, le=100000)
    extra_cost: Optional[float] = Field(None, ge=0, le=10000000)
    markup_percent: Optional[float] = Field(None, ge=-100, le=10000)


class ProjectCreate(ProjectBase):
    name: str = Field(..., min_length=1, max_length=120)
    job_ids: List[int] = []

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Proje adı boş olamaz.")
        return v


class ProjectUpdate(ProjectBase):
    name: Optional[str] = Field(None, min_length=1, max_length=120)
    # PUT ile elektrik ücretini "genel ayar"a döndürmek için açıkça null gönderilir
    clear_electricity_rate: bool = False


class ProjectJobsAdd(BaseModel):
    job_ids: List[int] = Field(..., min_length=1, max_length=5000)
