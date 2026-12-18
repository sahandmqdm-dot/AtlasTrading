"""Explicit, read-only Rial-to-USD-equivalent conversions using USDT/IRR as proxy.

USDT is not USD: results are labelled USD-equivalent and never fed into risk sizing.
"""
from __future__ import annotations
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


@dataclass(frozen=True, slots=True)
class RialUsdConversion:
    rial_amount: Decimal
    usdt_irr_rate: Decimal
    usd_equivalent: Decimal
    toman_amount: Decimal
    source: str = "Ramzinex USDT/IRR public spot"
    basis: str = "USDT proxy; not an independently verified USD/IRR rate"


def convert_rial_to_usd_equivalent(rial_amount: object, usdt_irr_rate: object) -> RialUsdConversion:
    """Convert IRR to USD-equivalent by dividing by the IRR/USDT spot proxy.

    Inputs must be rial-denominated, not toman. Decimal arithmetic is used to
    avoid floating point display drift. This utility is presentation-only.
    """
    try:
        amount = Decimal(str(rial_amount))
        rate = Decimal(str(usdt_irr_rate))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("rial amount and rate must be numeric") from exc
    if not amount.is_finite() or amount < 0:
        raise ValueError("rial amount must be finite and non-negative")
    if not rate.is_finite() or rate <= 0:
        raise ValueError("USDT/IRR rate must be finite and positive")
    return RialUsdConversion(
        rial_amount=amount,
        usdt_irr_rate=rate,
        usd_equivalent=amount / rate,
        toman_amount=amount / Decimal(10),
    )


def extract_usdt_irr_rate(market_rows: object) -> Decimal:
    """Select the USDT/IRR ticker from normalized Ramzinex market rows."""
    if not isinstance(market_rows, (list, tuple)):
        raise ValueError("market rows must be a list")
    candidates = [row for row in market_rows if isinstance(row, dict)
                  and str(row.get("base", "")).upper() == "USDT"
                  and str(row.get("quote", "")).upper() == "IRR"]
    if len(candidates) != 1:
        raise ValueError("USDT/IRR market is missing or ambiguous")
    rate = candidates[0].get("last")
    try:
        result = Decimal(str(rate))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("USDT/IRR rate is invalid") from exc
    if not result.is_finite() or result <= 0:
        raise ValueError("USDT/IRR rate must be finite and positive")
    return result
