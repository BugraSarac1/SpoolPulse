"""Uygulama bağlamı (DI): veritabanı, olay yayıncısı, yazıcı yöneticisi."""
from __future__ import annotations

from typing import Iterator

from fastapi import Request
from sqlalchemy.orm import Session

from app.config import AppConfig
from app.database import init_db, make_engine, make_session_factory, session_scope
from app.services.events import EventBus
from app.services.printer_manager import PrinterManager


class AppContext:
    def __init__(self, config: AppConfig) -> None:
        config.ensure_dirs()
        self.config = config
        self.engine = make_engine(config.db_path)
        init_db(self.engine)
        self.session_factory = make_session_factory(self.engine)
        self.bus = EventBus()
        self.manager = PrinterManager(self.session_factory, config, self.bus)
        self.cloud_pending = None  # doğrulama kodu bekleyen Bambu Cloud girişi (yalnızca bellekte)

    def session(self):
        return session_scope(self.session_factory)

    def settings(self):
        from app.services import settings_service

        with self.session() as s:
            return settings_service.effective(s, self.config)


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def get_db(request: Request) -> Iterator[Session]:
    ctx: AppContext = request.app.state.ctx
    with session_scope(ctx.session_factory) as s:
        yield s
