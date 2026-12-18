"""Fail-closed mark-price risk assessment for linear isolated futures.

This module does not place orders and does not read wallet/account balances.
Liquidation estimates are explicitly approximate unless supplied by the exchange.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite

from atlas.trading.models import Direction
from atlas.trading.risk import estimate_liquidation_price


@dataclass(frozen=True, slots=True)
class FuturesRiskInput:
    symbol: str
    direction: Direction
    entry_price: float
    mark_price: float
    quantity: float
    leverage: float
    maintenance_margin_rate: float
    tier_source: str
    tier_fetched_at: datetime
    tier_symbol: str
    max_leverage: float
    margin_mode: str = "isolated"
    contract_type: str = "linear"
    exchange_liquidation_price: float | None = None
    liquidation_price_source: str | None = None
    now: datetime | None = None
    max_tier_age_seconds: int = 900
    mark_price_source: str | None = None
    mark_fetched_at: datetime | None = None
    max_mark_age_seconds: int = 30


@dataclass(frozen=True, slots=True)
class FuturesRiskReport:
    allowed: bool
    status: str
    symbol: str
    mark_price: float | None
    liquidation_price: float | None
    liquidation_distance_pct: float | None
    notional: float | None
    maintenance_margin_rate: float | None
    tier_source: str | None
    reasons: tuple[str, ...]
    direction: Direction | None = None
    mark_price_source: str | None = None
    mark_fetched_at: datetime | None = None
    max_mark_age_seconds: int = 30
    tier_fetched_at: datetime | None = None
    max_tier_age_seconds: int = 900


def _positive_finite(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and isfinite(float(value))
        and float(value) > 0
    )


def assess_futures_position_risk(data: FuturesRiskInput) -> FuturesRiskReport:
    """Assess mark-to-liquidation buffer; unsupported/stale evidence blocks entry.

    Scope is deliberately limited to linear, isolated positions. Cross/portfolio
    margin and inverse contracts require exchange-specific account calculations.
    """
    reasons: list[str] = []
    symbol = data.symbol.strip().upper() if isinstance(data.symbol, str) else ""
    tier_symbol = data.tier_symbol.strip().upper() if isinstance(data.tier_symbol, str) else ""
    if not symbol or symbol != tier_symbol:
        reasons.append("risk tier symbol does not match the requested instrument")
    if data.margin_mode != "isolated":
        reasons.append("only isolated margin risk is currently supported")
    if data.contract_type != "linear":
        reasons.append("only linear contracts are currently supported")
    if not isinstance(data.direction, Direction):
        reasons.append("position direction is invalid")
    for name, value in (
        ("entry price", data.entry_price),
        ("mark price", data.mark_price),
        ("quantity", data.quantity),
        ("leverage", data.leverage),
        ("maximum leverage", data.max_leverage),
    ):
        if not _positive_finite(value):
            reasons.append(f"{name} is missing or invalid")
    if (
        isinstance(data.maintenance_margin_rate, bool)
        or not isinstance(data.maintenance_margin_rate, (int, float))
        or not isfinite(float(data.maintenance_margin_rate))
        or not 0 < float(data.maintenance_margin_rate) < 1
    ):
        reasons.append("exchange maintenance-margin rate is missing or invalid")
    if not isinstance(data.tier_source, str) or not data.tier_source.strip():
        reasons.append("exchange risk-tier source is missing")
    if not isinstance(data.mark_price_source, str) or not data.mark_price_source.strip():
        reasons.append("mark-price source is missing")
    if (
        not isinstance(data.mark_fetched_at, datetime)
        or data.mark_fetched_at.tzinfo is None
        or data.mark_fetched_at.utcoffset() is None
    ):
        reasons.append("mark-price retrieval timestamp is missing or timezone-naive")
    if (
        isinstance(data.max_mark_age_seconds, bool)
        or not isinstance(data.max_mark_age_seconds, int)
        or data.max_mark_age_seconds <= 0
    ):
        reasons.append("mark-price maximum age is invalid")
    if not isinstance(data.tier_fetched_at, datetime) or data.tier_fetched_at.tzinfo is None:
        reasons.append("risk-tier retrieval timestamp is missing or timezone-naive")
    if (
        isinstance(data.max_tier_age_seconds, bool)
        or not isinstance(data.max_tier_age_seconds, int)
        or data.max_tier_age_seconds <= 0
    ):
        reasons.append("risk-tier maximum age is invalid")
    now = data.now or datetime.now(UTC)
    now_valid = isinstance(now, datetime) and now.tzinfo is not None and now.utcoffset() is not None
    if not now_valid:
        reasons.append("risk assessment time must be timezone-aware")
    if (
        now_valid
        and isinstance(data.tier_fetched_at, datetime)
        and data.tier_fetched_at.tzinfo is not None
        and data.tier_fetched_at.utcoffset() is not None
    ):
        age = (now - data.tier_fetched_at).total_seconds()
        if age < -30:
            reasons.append("risk-tier timestamp is in the future")
        elif isinstance(data.max_tier_age_seconds, int) and age > data.max_tier_age_seconds:
            reasons.append("exchange risk-tier data is stale")
    if (
        now_valid
        and isinstance(data.mark_fetched_at, datetime)
        and data.mark_fetched_at.tzinfo is not None
        and data.mark_fetched_at.utcoffset() is not None
    ):
        mark_age = (now - data.mark_fetched_at).total_seconds()
        if mark_age < -5:
            reasons.append("mark-price timestamp is in the future")
        elif isinstance(data.max_mark_age_seconds, int) and mark_age > data.max_mark_age_seconds:
            reasons.append("mark-price data is stale")
    if (
        _positive_finite(data.leverage)
        and _positive_finite(data.max_leverage)
        and data.leverage > data.max_leverage
    ):
        reasons.append("requested leverage exceeds the exchange tier maximum")

    exchange_liq = data.exchange_liquidation_price
    if exchange_liq is not None and (
        not _positive_finite(exchange_liq)
        or not isinstance(data.liquidation_price_source, str)
        or not data.liquidation_price_source.strip()
    ):
        reasons.append("exchange liquidation price or its source is invalid")

    if reasons:
        return FuturesRiskReport(
            False,
            "UNKNOWN",
            symbol,
            None,
            None,
            None,
            None,
            None,
            data.tier_source if isinstance(data.tier_source, str) else None,
            tuple(reasons),
            data.direction if isinstance(data.direction, Direction) else None,
            data.mark_price_source if isinstance(data.mark_price_source, str) else None,
            data.mark_fetched_at if isinstance(data.mark_fetched_at, datetime) else None,
            data.max_mark_age_seconds,
            data.tier_fetched_at if isinstance(data.tier_fetched_at, datetime) else None,
            data.max_tier_age_seconds,
        )

    try:
        if exchange_liq is not None:
            liquidation = float(exchange_liq)
        else:
            liquidation = estimate_liquidation_price(
                data.direction,
                float(data.entry_price),
                leverage=float(data.leverage),
                maintenance_margin_rate=float(data.maintenance_margin_rate),
            )
        mark = float(data.mark_price)
        if data.direction == Direction.LONG:
            if liquidation < 0 or liquidation >= mark:
                raise ValueError("LONG liquidation price is not below current mark price")
            # At 1x the simplified isolated formula yields zero: there is no
            # positive theoretical liquidation threshold under this model.
            distance = 100.0 if liquidation == 0 else (mark - liquidation) / mark * 100
        else:
            if liquidation <= mark:
                raise ValueError("SHORT liquidation price is not above current mark price")
            distance = (liquidation - mark) / mark * 100
        notional = mark * float(data.quantity)
    except (ValueError, TypeError, OverflowError) as exc:
        return FuturesRiskReport(
            False,
            "UNKNOWN",
            symbol,
            float(data.mark_price),
            None,
            None,
            None,
            float(data.maintenance_margin_rate),
            data.tier_source,
            (str(exc),),
            data.direction,
            data.mark_price_source,
            data.mark_fetched_at,
            data.max_mark_age_seconds,
            data.tier_fetched_at,
            data.max_tier_age_seconds,
        )

    if distance <= 1.0:
        status = "LIQUIDATION_NEAR"
        allowed = False
        reasons.append("mark price is within 1% of liquidation")
    elif distance <= 2.0:
        status = "CRITICAL"
        allowed = False
        reasons.append("liquidation buffer is critically low")
    elif distance <= 5.0:
        status = "WARNING"
        allowed = True
        reasons.append("liquidation buffer is in warning range")
    else:
        status = "NORMAL"
        allowed = True
        reasons.append("mark-price liquidation buffer is within configured normal range")

    return FuturesRiskReport(
        allowed,
        status,
        symbol,
        mark,
        liquidation,
        distance,
        notional,
        float(data.maintenance_margin_rate),
        data.tier_source.strip(),
        tuple(reasons),
        data.direction,
        data.mark_price_source.strip(),
        data.mark_fetched_at,
        data.max_mark_age_seconds,
        data.tier_fetched_at,
        data.max_tier_age_seconds,
    )
