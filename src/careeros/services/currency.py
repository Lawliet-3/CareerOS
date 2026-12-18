from __future__ import annotations

import json
import math

from careeros.config import get_settings

_DEFAULT_RATES_TO_USD: dict[str, float] = {
    "USD": 1.0,
    "EUR": 1.08,
    "GBP": 1.27,
    "CAD": 0.73,
    "AUD": 0.65,
    "SGD": 0.75,
    "CHF": 1.13,
    "THB": 0.029,
    "JPY": 0.0067,
    "INR": 0.012,
}


def get_fx_rates_to_usd() -> dict[str, float]:
    rates = dict(_DEFAULT_RATES_TO_USD)
    raw_override = get_settings().fx_rates_json
    if not raw_override or not raw_override.strip():
        return rates
    try:
        parsed = json.loads(raw_override)
    except ValueError:
        return rates
    if not isinstance(parsed, dict):
        return rates
    for key, value in parsed.items():
        if not isinstance(key, str) or isinstance(value, bool):
            continue
        if isinstance(value, (int, float)) and math.isfinite(value) and value > 0:
            code = key.strip().upper()
            if code:
                rates[code] = float(value)
    return rates


def supported_currencies() -> list[str]:
    return sorted(get_fx_rates_to_usd().keys())


def convert_currency(
    amount: int,
    from_currency: str | None,
    to_currency: str,
    *,
    rates_to_usd: dict[str, float] | None = None,
) -> int | None:
    if not from_currency or not from_currency.strip():
        return None
    src = from_currency.strip().upper()
    dst = to_currency.strip().upper()
    if not dst:
        return None
    if src == dst:
        return amount

    rates = rates_to_usd or get_fx_rates_to_usd()
    src_rate = rates.get(src)
    dst_rate = rates.get(dst)
    if src_rate is None or dst_rate is None or src_rate <= 0 or dst_rate <= 0:
        return None
    return round(amount * src_rate / dst_rate)
