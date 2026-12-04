"""Conservative multi-exchange price comparison primitives (read-only)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite
from statistics import median


@dataclass(frozen=True, slots=True)
class MarketQuote:
    exchange: str
    symbol: str
    base_currency: str
    quote_currency: str
    market_type: str
    price: float
    timestamp: datetime
    price_kind: str = "last"

    def __post_init__(self) -> None:
        for field in (
            "exchange",
            "symbol",
            "base_currency",
            "quote_currency",
            "market_type",
            "price_kind",
        ):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} must be a non-empty string")
        if (
            isinstance(self.price, bool)
            or not isinstance(self.price, (int, float))
            or not isfinite(float(self.price))
            or self.price <= 0
        ):
            raise ValueError("price must be finite and positive")
        if (
            not isinstance(self.timestamp, datetime)
            or self.timestamp.tzinfo is None
            or self.timestamp.utcoffset() is None
        ):
            raise ValueError("timestamp must be timezone-aware")


@dataclass(frozen=True, slots=True)
class PriceComparison:
    status: str
    base_currency: str
    quote_currency: str
    market_type: str
    price_kind: str
    reference_price: float | None
    quote_count: int
    max_deviation_pct: float | None
    quotes: tuple[MarketQuote, ...]
    excluded: tuple[tuple[MarketQuote, str], ...]


def compare_market_quotes(
    quotes: Iterable[MarketQuote],
    *,
    max_age_seconds: float = 30.0,
    max_deviation_pct: float = 2.0,
    now: datetime | None = None,
) -> PriceComparison:
    """Compare only quotes with equivalent instrument/unit and fresh timestamps.

    Uses median as a robust reference. Stale and incompatible rows are excluded;
    excessive dispersion returns a warning status rather than a trusted reference.
    """
    if (
        isinstance(max_age_seconds, bool)
        or not isinstance(max_age_seconds, (int, float))
        or not isfinite(float(max_age_seconds))
        or max_age_seconds <= 0
    ):
        raise ValueError("max_age_seconds must be finite and positive")
    if (
        isinstance(max_deviation_pct, bool)
        or not isinstance(max_deviation_pct, (int, float))
        or not isfinite(float(max_deviation_pct))
        or max_deviation_pct <= 0
    ):
        raise ValueError("max_deviation_pct must be finite and positive")
    current = now or datetime.now(UTC)
    if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    rows = tuple(quotes)
    if any(not isinstance(row, MarketQuote) for row in rows):
        raise ValueError("quotes must contain only MarketQuote instances")
    if not rows:
        return PriceComparison("INSUFFICIENT_SOURCES", "", "", "", "", None, 0, None, (), ())
    anchor = rows[0]
    excluded: list[tuple[MarketQuote, str]] = []
    eligible: list[MarketQuote] = []
    seen: set[str] = set()
    for quote in rows:
        reason = None
        if quote.exchange.lower() in seen:
            reason = "DUPLICATE_EXCHANGE"
        elif quote.base_currency.upper() != anchor.base_currency.upper():
            reason = "BASE_CURRENCY_MISMATCH"
        elif quote.quote_currency.upper() != anchor.quote_currency.upper():
            reason = "QUOTE_UNIT_MISMATCH"
        elif quote.market_type.lower() != anchor.market_type.lower():
            reason = "MARKET_TYPE_MISMATCH"
        elif quote.price_kind.lower() != anchor.price_kind.lower():
            reason = "PRICE_KIND_MISMATCH"
        else:
            age = (current - quote.timestamp.astimezone(UTC)).total_seconds()
            if age < -max_age_seconds:
                reason = "FUTURE_TIMESTAMP"
            elif age > max_age_seconds:
                reason = "STALE"
        if reason:
            excluded.append((quote, reason))
        else:
            seen.add(quote.exchange.lower())
            eligible.append(quote)
    if len(eligible) < 2:
        status = (
            "STALE_DATA"
            if any(reason == "STALE" for _, reason in excluded)
            else "INSUFFICIENT_SOURCES"
        )
        return PriceComparison(
            status,
            anchor.base_currency.upper(),
            anchor.quote_currency.upper(),
            anchor.market_type.lower(),
            anchor.price_kind.lower(),
            None,
            len(eligible),
            None,
            tuple(eligible),
            tuple(excluded),
        )
    reference = float(median(q.price for q in eligible))
    deviations = [abs(q.price - reference) / reference * 100 for q in eligible]
    max_dev = max(deviations)
    status = "COMPARABLE" if max_dev <= max_deviation_pct else "PRICE_DISPERSION_HIGH"
    return PriceComparison(
        status,
        anchor.base_currency.upper(),
        anchor.quote_currency.upper(),
        anchor.market_type.lower(),
        anchor.price_kind.lower(),
        reference,
        len(eligible),
        max_dev,
        tuple(eligible),
        tuple(excluded),
    )
