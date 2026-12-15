"""FastAPI uygulama fabrikası.

Çalıştırma:  uvicorn --factory app.main:create_app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import jobs, printer, projects, settings, spools, stats
from app.config import STATIC_DIR, AppConfig, load_config
from app.context import AppContext
from app.services import seed, settings_service

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("spoolpulse")


class RevalidatedStaticFiles(StaticFiles):
    """Arayüz dosyaları her açılışta sunucuya sorulur (ETag ile; değişmediyse 304). Cache-Control
    olmadan tarayıcı app.js'i tahmini süre önbellekte tutar ve güncellemeden sonra eski kodla çalışır."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers.setdefault("Cache-Control", "no-cache")
        return response


def create_app(config: Optional[AppConfig] = None) -> FastAPI:
    config = config or load_config()
    ctx = AppContext(config)

    with ctx.session() as s:
        settings_service.ensure_currency(s)  # örnek veri eklenmeden önce: yalnızca gerçek veriye bakar
    if config.seed_sample_data:
        with ctx.session() as s:
            if seed.seed_if_needed(s, config.thumbnails_dir):
                log.info("Örnek makaralar ve baskı geçmişi eklendi.")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        ctx.bus.bind_loop(asyncio.get_running_loop())
        if config.start_services:
            ctx.manager.start()
            log.info("Yazıcı modu: %s", ctx.manager.mode)
        try:
            yield
        finally:
            ctx.manager.stop()
            ctx.engine.dispose()

    app = FastAPI(title="SpoolPulse", version="1.1.0", lifespan=lifespan,
                  description="Unofficial open-source filament & print tracker for Bambu Lab printers")
    app.state.ctx = ctx

    for router in (printer.router, spools.router, jobs.router, projects.router, settings.router, stats.router):
        app.include_router(router)

    app.mount("/thumbnails", StaticFiles(directory=str(config.thumbnails_dir)), name="thumbnails")
    app.mount("/static", RevalidatedStaticFiles(directory=str(STATIC_DIR)), name="static")

    brand = STATIC_DIR / "brand"

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return FileResponse(brand / "favicon-64.png", media_type="image/png")

    @app.get("/apple-touch-icon.png", include_in_schema=False)
    @app.get("/apple-touch-icon-precomposed.png", include_in_schema=False)
    def apple_touch_icon():
        return FileResponse(brand / "apple-touch-icon.png", media_type="image/png")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    return app
