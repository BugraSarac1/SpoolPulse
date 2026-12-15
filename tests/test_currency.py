"""Para birimi verinin parçasıdır, arayüz dilinin değil.

Eskiden ayar boşken para birimi dile göre seçiliyordu: Türkçede 100 TL olan proje, İngilizceye geçince
100 $ görünüyordu. Artık para birimi bir kez seçilip saklanır; gerçek tutarlar asla dönüştürülmez.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import Setting, Spool
from app.services import energy, settings_service
from tests.conftest import _config


def _app(tmp_path, seed=False):
    return create_app(_config(tmp_path, seed_sample_data=seed))


def test_existing_install_with_real_data_is_pinned_to_try(tmp_path):
    app = _app(tmp_path)
    with app.state.ctx.session() as s:
        s.add(Spool(material="PLA", color_hex="#000000", price_per_kg=750.0))
        s.query(Setting).filter(Setting.key == "currency_checked").delete()
    app2 = _app(tmp_path)  # yeni sürümle yeniden başlatma
    with app2.state.ctx.session() as s:
        assert settings_service.get_value(s, "currency") == "TRY"
        assert s.query(Spool).one().price_per_kg == 750.0  # tutar olduğu gibi


def test_fresh_install_waits_for_a_choice(tmp_path):
    app = _app(tmp_path)
    with app.state.ctx.session() as s:
        assert settings_service.get_value(s, "currency") == ""


def test_first_choice_adapts_default_electricity_price_and_sample_prices(tmp_path):
    app = _app(tmp_path, seed=True)
    with app.state.ctx.session() as s:
        try_prices = sorted(sp.price_per_kg for sp in s.query(Spool).all())
    with TestClient(app) as c:
        view = c.put("/api/settings", json={"currency": "usd"}).json()
        assert view["currency"] == "USD"
        assert view["electricity_price"] == energy.REFERENCE_TARIFFS["USD"]  # 3 "USD"/kWh değil
        factor = energy.REFERENCE_TARIFFS["USD"] / energy.REFERENCE_TARIFFS["TRY"]
        usd = sorted(sp["price_per_kg"] for sp in c.get("/api/spools?status=all").json())
        assert usd == [round(p * factor, 2) for p in try_prices]
        assert 10 < usd[0] < 60  # makul bir USD/kg fiyatı


def test_user_entered_electricity_price_is_kept(tmp_path):
    with TestClient(_app(tmp_path)) as c:
        c.put("/api/settings", json={"electricity_price": 2.5})
        assert c.put("/api/settings", json={"currency": "EUR"}).json()["electricity_price"] == 2.5


def test_changing_currency_never_converts_real_data(tmp_path):
    app = _app(tmp_path)
    with TestClient(app) as c:
        c.put("/api/settings", json={"currency": "TRY"})
        sid = c.post("/api/spools", json={"brand": "X", "material": "PLA", "color_name": "Siyah", "color_hex": "#000000",
                                          "price_per_kg": 800}).json()["id"]
        pid = c.post("/api/projects", json={"name": "P", "extra_cost": 100}).json()["id"]
        price_before = c.get("/api/settings").json()["electricity_price"]
        view = c.put("/api/settings", json={"currency": "USD"}).json()
        assert view["electricity_price"] == price_before  # ilk seçim değil: dokunulmaz
        assert c.get(f"/api/spools/{sid}").json()["price_per_kg"] == 800
        assert c.get(f"/api/projects/{pid}").json()["extra_cost"] == 100


@pytest.mark.parametrize("code", ["", "TRY"])
def test_same_or_empty_currency_is_a_no_op(tmp_path, code):
    with TestClient(_app(tmp_path, seed=True)) as c:
        c.put("/api/settings", json={"currency": "TRY"})
        before = sorted(sp["price_per_kg"] for sp in c.get("/api/spools?status=all").json())
        c.put("/api/settings", json={"currency": code})
        assert sorted(sp["price_per_kg"] for sp in c.get("/api/spools?status=all").json()) == before
