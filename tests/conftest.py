from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import load_config
from app.context import AppContext
from app.main import create_app
from app.models import Spool
from app.services.threemf_builder import FilamentSpec, build_3mf


def _config(tmp_path, **kw):
    base = dict(
        data_dir=tmp_path,
        env_printer_ip="",
        env_serial="",
        env_access_code="",
        start_services=False,
        seed_sample_data=False,
        env_path=tmp_path / ".env",  # gerçek .env dosyasına asla dokunma
    )
    base.update(kw)
    return load_config(**base)


@pytest.fixture
def config(tmp_path):
    return _config(tmp_path)


@pytest.fixture
def ctx(config):
    c = AppContext(config)
    yield c
    c.engine.dispose()


@pytest.fixture
def client(config):
    app = create_app(config)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def make_spool(ctx):
    def _make(material="PLA", color="#161616", remaining=1000.0, price=750.0, **kw):
        with ctx.session() as s:
            sp = Spool(
                brand=kw.pop("brand", "Test"),
                material=material,
                color_name=kw.pop("color_name", "Renk"),
                color_hex=color,
                initial_weight_g=kw.pop("initial", 1000.0),
                remaining_g=remaining,
                price_per_kg=price,
                status=kw.pop("status", "active"),
                **kw,
            )
            s.add(sp)
            s.flush()
            return sp.id

    return _make


@pytest.fixture
def sample_3mf():
    def _make(name="Test Parça", filaments=None, prediction_s=3600, **kw):
        filaments = filaments or [FilamentSpec(type="PLA", color="#000000", used_g=50.0, used_m=16.77)]
        return build_3mf(name, filaments, prediction_s=prediction_s, **kw)

    return _make
