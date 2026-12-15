"""Uygulama yapılandırması: yollar ve ortam değişkenleri."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"

load_dotenv(BASE_DIR / ".env")


@dataclass
class AppConfig:
    data_dir: Path
    env_printer_ip: str = ""
    env_serial: str = ""
    env_access_code: str = ""
    start_services: bool = True
    seed_sample_data: bool = True
    db_filename: str = "bambu_tracker.db"
    env_path: Path = BASE_DIR / ".env"
    extra: dict = field(default_factory=dict)

    @property
    def db_path(self) -> Path:
        return self.data_dir / self.db_filename

    @property
    def thumbnails_dir(self) -> Path:
        return self.data_dir / "thumbnails"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.thumbnails_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)


def load_config(**overrides) -> AppConfig:
    data_dir = Path(os.environ.get("BAMBU_DATA_DIR", BASE_DIR / "data")).expanduser()
    cfg = AppConfig(
        data_dir=data_dir,
        env_printer_ip=os.environ.get("BAMBU_PRINTER_IP", "").strip(),
        env_serial=os.environ.get("BAMBU_SERIAL", "").strip(),
        env_access_code=os.environ.get("BAMBU_ACCESS_CODE", "").strip(),
    )
    for key, value in overrides.items():
        setattr(cfg, key, value)
    if not isinstance(cfg.data_dir, Path):
        cfg.data_dir = Path(cfg.data_dir)
    return cfg
