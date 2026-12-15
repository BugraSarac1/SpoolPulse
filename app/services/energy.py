"""Elektrik maliyeti için referans değerler: yazıcı modeline göre ortalama güç ve
para birimine göre referans konut elektrik tarifesi (kWh başına).

Tarifeler yaklaşık, vergiler dahil konut fiyatlarıdır ve yalnızca öneri olarak kullanılır;
kullanıcı kendi para birimi için değeri Ayarlar'dan değiştirebilir (`reference_tariffs`).
"""
from __future__ import annotations

import json
from typing import Dict, Optional

from app.services.printer_models import DEFAULT_AVG_WATTS, PrinterModel

# Para birimi -> referans konut tarifesi (birim / kWh)
REFERENCE_TARIFFS: Dict[str, float] = {
    "TRY": 4.60,
    "USD": 0.18,
    "EUR": 0.29,
    "GBP": 0.25,
    "CHF": 0.32,
    "CAD": 0.14,
    "AUD": 0.33,
    "JPY": 31.0,
    "CNY": 0.56,
    "INR": 7.5,
    "BRL": 0.85,
    "MXN": 1.6,
    "PLN": 1.10,
    "CZK": 6.0,
    "HUF": 70.0,
    "SEK": 2.0,
    "NOK": 1.6,
    "DKK": 2.4,
    "KRW": 160.0,
    "RUB": 7.0,
    "AZN": 0.12,
    "UAH": 4.3,
}
FALLBACK_TARIFF_USD = REFERENCE_TARIFFS["USD"]


def parse_overrides(raw: str) -> Dict[str, float]:
    """Ayarlarda JSON olarak saklanan kullanıcı tarifeleri: {"TRY": 4.9}."""
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return {}
    out: Dict[str, float] = {}
    if isinstance(data, dict):
        for code, value in data.items():
            try:
                v = float(value)
            except (TypeError, ValueError):
                continue
            if v >= 0 and isinstance(code, str) and code.strip():
                out[code.strip().upper()[:3]] = round(v, 4)
    return out


def tariffs(overrides: Optional[Dict[str, float]] = None) -> Dict[str, float]:
    merged = dict(REFERENCE_TARIFFS)
    merged.update(overrides or {})
    return merged


def reference_tariff(currency: str, overrides: Optional[Dict[str, float]] = None) -> Optional[float]:
    """Para biriminin referans kWh fiyatı; bilinmiyorsa None."""
    return tariffs(overrides).get((currency or "").strip().upper())


def avg_watts(model: Optional[PrinterModel]) -> int:
    return model.avg_watts if model is not None else DEFAULT_AVG_WATTS


def hourly_cost(watts: float, price_per_kwh: float) -> float:
    """Saatlik elektrik maliyeti = (W / 1000) × kWh fiyatı."""
    return round(max(0.0, float(watts or 0)) / 1000.0 * max(0.0, float(price_per_kwh or 0)), 4)


def suggestion(model: Optional[PrinterModel], currency: str,
               overrides: Optional[Dict[str, float]] = None) -> dict:
    """"Yazıcı Modelime Göre Öner": güç + tarife + saatlik maliyet."""
    watts = avg_watts(model)
    price = reference_tariff(currency, overrides)
    return {
        "model_key": model.key if model is not None else "",
        "model_name": model.display_name if model is not None else "",
        "avg_watts": watts,
        "currency": (currency or "").upper(),
        "price_per_kwh": price,
        "hourly_cost": hourly_cost(watts, price) if price is not None else None,
    }
