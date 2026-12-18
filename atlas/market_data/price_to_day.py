"""PriceToDay public USD/IRR free-market quote adapter.

This is an independent USD/IRR reference. It must never be merged into
Atlas's USDT/IRR consensus because USD cash and USDT can trade at different
premiums in the Iranian market.
"""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from time import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import json


API_URL = "https://api.priceto.day/v1/latest/irr/usd"
DEFAULT_STALE_AFTER_SECONDS = 60 * 60


class PriceToDayError(RuntimeError):
    """Raised when the PriceToDay response cannot be trusted."""


def _positive_decimal(value: Any, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise PriceToDayError(f"Invalid {field}") from exc
    if not result.is_finite() or result <= 0:
        raise PriceToDayError(f"{field} must be finite and positive")
    return result


def _parse_timestamp(value: Any) -> float:
    if not isinstance(value, str) or not value.strip():
        raise PriceToDayError("Missing source timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PriceToDayError("Invalid source timestamp") from exc
    if parsed.tzinfo is None:
        raise PriceToDayError("Source timestamp must include timezone")
    return parsed.astimezone(UTC).timestamp()


def fetch_usd_irr(
    timeout: float = 5.0,
    stale_after_seconds: int = DEFAULT_STALE_AFTER_SECONDS,
    now: float | None = None,
) -> dict[str, Any]:
    """Fetch USD cash price in IRR and normalize a display copy to Toman."""
    if timeout <= 0 or stale_after_seconds <= 0:
        raise ValueError("timeout and stale_after_seconds must be positive")
    request = Request(
        API_URL,
        headers={"Accept": "application/json", "User-Agent": "AtlasTradingAI-FX/1.0"},
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise PriceToDayError(f"HTTP {response.status}")
            payload = json.loads(response.read().decode("utf-8"))
    except PriceToDayError:
        raise
    except (HTTPError, URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PriceToDayError(f"PriceToDay unavailable: {type(exc).__name__}") from exc

    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise PriceToDayError("Malformed PriceToDay response")
    rate_irr = _positive_decimal(payload.get("price"), "USD/IRR price")
    high_irr = _positive_decimal(payload.get("high"), "USD/IRR high")
    low_irr = _positive_decimal(payload.get("low"), "USD/IRR low")
    if low_irr > high_irr or not (low_irr <= rate_irr <= high_irr):
        raise PriceToDayError("USD/IRR OHLC range is inconsistent")

    source_ts = _parse_timestamp(payload.get("time"))
    received_ts = float(time() if now is None else now)
    if received_ts <= 0:
        raise ValueError("now must be a positive Unix timestamp")
    age = max(0.0, received_ts - source_ts)
    return {
        "provider": "PriceToDay",
        "market": "USD/IRR",
        "rate_irr_per_usd": str(rate_irr),
        "rate_toman_per_usd": str(rate_irr / Decimal(10)),
        "high_irr": str(high_irr),
        "low_irr": str(low_irr),
        "high_toman": str(high_irr / Decimal(10)),
        "low_toman": str(low_irr / Decimal(10)),
        "source_timestamp": source_ts,
        "source_time": datetime.fromtimestamp(source_ts, UTC).isoformat(),
        "received_timestamp": received_ts,
        "age_seconds": age,
        "stale": age > stale_after_seconds,
        "status": "stale" if age > stale_after_seconds else "fresh",
        "basis": "PriceToDay Iranian free-market USD/IRR reference; IRR converted to Toman",
        "unit_raw": "IRR",
    }
