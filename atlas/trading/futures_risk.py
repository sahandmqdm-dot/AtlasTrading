"""Fail-closed mark-price risk assessment for linear isolated futures.

This module does not place orders and does not read wallet/account balances.
Liquidation estimates are explicitly approximate unless supplied by the exchange.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite

from atlas.trading.models import Direction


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
    maintenance_margin_deduction: float = 0.0
    extra_margin: float = 0.0
    taker_fee_rate: float = 0.0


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



def estimate_isolated_linear_liquidation_price(
    direction: Direction,
    entry_price: float,
    quantity: float,
    leverage: float,
    maintenance_margin_rate: float,
    *,
    maintenance_margin_deduction: float = 0.0,
    extra_margin: float = 0.0,
    taker_fee_rate: float = 0.0,
) -> float:
    """Estimate Bybit-style isolated USDT-linear liquidation price.

    Uses exchange tier MMR and maintenance-margin deduction. The formula is
    still an estimate: it does not model cross/portfolio margin, funding
    accrual, wallet balance, partial liquidation, or account-specific fees.
    """
    if not isinstance(direction, Direction):
        raise ValueError("Direction must be a Direction enum")
    values = {
        "entry price": entry_price,
        "quantity": quantity,
        "leverage": leverage,
        "maintenance margin rate": maintenance_margin_rate,
        "maintenance margin deduction": maintenance_margin_deduction,
        "extra margin": extra_margin,
        "taker fee rate": taker_fee_rate,
    }
    for label, value in values.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
            raise ValueError(f"{label} must be finite numeric")
    entry = float(entry_price)
    qty = float(quantity)
    lev = float(leverage)
    mmr = float(maintenance_margin_rate)
    deduction = float(maintenance_margin_deduction)
    added_margin = float(extra_margin)
    fee_rate = float(taker_fee_rate)
    if entry <= 0 or qty <= 0 or lev < 1:
        raise ValueError("entry, quantity and leverage are outside valid bounds")
    if not 0 <= mmr < 1 or deduction < 0 or added_margin < 0 or not 0 <= fee_rate < 1:
        raise ValueError("maintenance margin, deduction, extra margin or fee rate is invalid")
    position_value = entry * qty
    if direction == Direction.LONG:
        numerator = (
            position_value - position_value / lev
            - added_margin / (1 - fee_rate) - deduction
        )
        denominator = qty * (1 - mmr)
    else:
        numerator = (
            position_value + position_value / lev
            + added_margin / (1 + fee_rate) + deduction
        )
        denominator = qty * (1 + mmr)
    if not isfinite(numerator) or not isfinite(denominator) or denominator <= 0:
        raise ValueError("liquidation calculation overflow or invalid denominator")
    result = numerator / denominator
    if not isfinite(result) or result < 0:
        raise ValueError("liquidation price is invalid")
    return result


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
    for label, value in (
        ("maintenance-margin deduction", data.maintenance_margin_deduction),
        ("extra margin", data.extra_margin),
        ("taker fee rate", data.taker_fee_rate),
    ):
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not isfinite(float(value)) or float(value) < 0):
            reasons.append(f"{label} is missing or invalid")
    if isinstance(data.taker_fee_rate, (int, float)) and not isinstance(data.taker_fee_rate, bool) and data.taker_fee_rate >= 1:
        reasons.append("taker fee rate must be below 1")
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
            liquidation = estimate_isolated_linear_liquidation_price(
                data.direction,
                float(data.entry_price),
                float(data.quantity),
                float(data.leverage),
                float(data.maintenance_margin_rate),
                maintenance_margin_deduction=float(data.maintenance_margin_deduction),
                extra_margin=float(data.extra_margin),
                taker_fee_rate=float(data.taker_fee_rate),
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
