"""Read-only Nobitex spot market scanner.

Ranks markets within their native quote-currency groups; RLS and USDT turnover
are never compared as if they shared a unit. No trading or account operations.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any, Protocol


class StatsProvider(Protocol):
    def fetch_market_stats(self) -> list[dict[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class NobitexMarketCandidate:
    symbol: str
    base_currency: str
    quote_currency: str
    price: float
    price_unit: str
    change_24h_pct: float
    volume_base_24h: float
    volume_quote_24h: float
    spread_pct: float
    trend: str
    score: float


def _number(value: object) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) else None


def scan_nobitex_spot_markets(
    provider: StatsProvider,
    *,
    min_quote_volume: float = 0.0,
    max_spread_pct: float = 5.0,
    limit: int = 30,
) -> list[NobitexMarketCandidate]:
    """Rank one batched public stats response; score is relative per quote group."""
    if min_quote_volume < 0 or not isfinite(min_quote_volume):
        raise ValueError("min_quote_volume must be finite and non-negative")
    if max_spread_pct <= 0 or not isfinite(max_spread_pct):
        raise ValueError("max_spread_pct must be finite and positive")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be a positive integer")

    rows = provider.fetch_market_stats()
    valid: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("is_closed"):
            continue
        price = _number(row.get("last_price"))
        bid = _number(row.get("best_bid"))
        ask = _number(row.get("best_ask"))
        change = _number(row.get("day_change_pct"))
        base_volume = _number(row.get("volume_base"))
        quote_volume = _number(row.get("volume_quote"))
        symbol = row.get("symbol")
        quote = row.get("quote_currency")
        base = row.get("base_currency")
        if (
            not isinstance(symbol, str)
            or not isinstance(base, str)
            or quote not in {"RLS", "USDT"}
            or price is None
            or price <= 0
            or bid is None
            or ask is None
            or bid <= 0
            or ask < bid
            or change is None
            or base_volume is None
            or quote_volume is None
            or base_volume < 0
            or quote_volume < min_quote_volume
        ):
            continue
        mid = (bid + ask) / 2
        spread_pct = ((ask - bid) / mid) * 100 if mid > 0 else float("inf")
        if not isfinite(spread_pct) or spread_pct > max_spread_pct:
            continue
        valid.append(
            {
                "symbol": symbol,
                "base": base,
                "quote": quote,
                "price": price,
                "change": change,
                "base_volume": base_volume,
                "quote_volume": quote_volume,
                "spread": spread_pct,
                "price_unit": row.get("price_unit", quote),
            }
        )

    # Quote turnover is meaningful only relative to markets with the same quote.
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in valid:
        groups.setdefault(item["quote"], []).append(item)

    ranked: list[NobitexMarketCandidate] = []
    for quote, group in groups.items():
        volumes = sorted(item["quote_volume"] for item in group)
        for item in group:
            # Mid-rank percentile; a one-market group receives neutral liquidity.
            below = sum(value < item["quote_volume"] for value in volumes)
            equal = sum(value == item["quote_volume"] for value in volumes)
            percentile = (
                50.0
                if len(volumes) == 1
                else ((below + (equal - 1) / 2) / (len(volumes) - 1) * 100)
            )
            spread_score = max(0.0, 1.0 - item["spread"] / max_spread_pct) * 30
            volume_score = percentile * 0.40
            activity_score = min(abs(item["change"]), 20.0) / 20.0 * 20
            trend_score = min(abs(item["change"]), 10.0) / 10.0 * 10
            score = min(100.0, volume_score + spread_score + activity_score + trend_score)
            trend = (
                "BULLISH"
                if item["change"] > 0.25
                else "BEARISH"
                if item["change"] < -0.25
                else "NEUTRAL"
            )
            ranked.append(
                NobitexMarketCandidate(
                    symbol=item["symbol"],
                    base_currency=item["base"],
                    quote_currency=quote,
                    price=item["price"],
                    price_unit=item["price_unit"],
                    change_24h_pct=item["change"],
                    volume_base_24h=item["base_volume"],
                    volume_quote_24h=item["quote_volume"],
                    spread_pct=item["spread"],
                    trend=trend,
                    score=round(score, 2),
                )
            )
    return sorted(ranked, key=lambda item: item.score, reverse=True)[:limit]
