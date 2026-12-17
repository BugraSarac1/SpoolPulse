"""Uygulama yapılandırması: yollar ve ortam değişkenleri."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional

from dotenv import load_dotenv

APP_NAME = "SpoolPulse"
SOURCE_ROOT = Path(__file__).resolve().parent.parent


def is_frozen() -> bool:
    """PyInstaller ile paketlenmiş (SpoolPulse.exe) olarak mı çalışıyoruz?"""
    return bool(getattr(sys, "frozen", False))


def bundle_dir(frozen: Optional[bool] = None) -> Path:
    """Salt okunur program dosyaları (app/static ...). Paketliyken PyInstaller'ın açtığı klasör (sys._MEIPASS)."""
    frozen = is_frozen() if frozen is None else frozen
    if not frozen:
        return SOURCE_ROOT
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass) if meipass else Path(sys.executable).resolve().parent


def user_home_dir(env: Optional[Mapping[str, str]] = None, frozen: Optional[bool] = None,
                  platform: Optional[str] = None) -> Path:
    """Yazılabilir kullanıcı klasörü: .env, data/ ve logs/ burada durur.

    Kaynak koddan (run.py) çalışırken proje klasörüdür: eski davranış aynen korunur.
    Paketliyken Windows'ta %LOCALAPPDATA%\\SpoolPulse olur (Program Files'a yazma izni gerekmez).
    SPOOLPULSE_HOME her iki durumda da bu klasörü değiştirir.
    """
    env = os.environ if env is None else env
    frozen = is_frozen() if frozen is None else frozen
    platform = sys.platform if platform is None else platform
    override = (env.get("SPOOLPULSE_HOME") or "").strip()
    if override:
        return Path(override).expanduser()
    if not frozen:
        return SOURCE_ROOT
    if platform == "win32":
        local = (env.get("LOCALAPPDATA") or "").strip()
        base = Path(local) if local else Path.home() / "AppData" / "Local"
    elif platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        xdg = (env.get("XDG_DATA_HOME") or "").strip()
        base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / APP_NAME


def default_data_dir(env: Optional[Mapping[str, str]] = None, frozen: Optional[bool] = None,
                     platform: Optional[str] = None) -> Path:
    """BAMBU_DATA_DIR verilmişse o; yoksa <kullanıcı klasörü>/data (kaynak kodda: ./data)."""
    env = os.environ if env is None else env
    override = (env.get("BAMBU_DATA_DIR") or "").strip()
    if override:
        return Path(override).expanduser()
    return user_home_dir(env, frozen, platform) / "data"


BASE_DIR = bundle_dir()
STATIC_DIR = BASE_DIR / "app" / "static"
APP_HOME = user_home_dir()

load_dotenv(APP_HOME / ".env")


@dataclass
class AppConfig:
    data_dir: Path
    env_printer_ip: str = ""
    env_serial: str = ""
    env_access_code: str = ""
    start_services: bool = True
    seed_sample_data: bool = True
    db_filename: str = "bambu_tracker.db"
    env_path: Path = APP_HOME / ".env"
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
    data_dir = default_data_dir()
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
