"""Tier-aware isolated linear Futures liquidation-distance estimates.

This module requires an explicit exchange contract specification and maintenance
margin tier. It intentionally does not guess tier values or model cross margin.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from datetime import datetime

from atlas.market_data.futures_quality import validate_mark_price
from enum import StrEnum

D = Decimal


class PositionSide(StrEnum):
    LONG = "long"
    SHORT = "short"


class LiquidationStatus(StrEnum):
    NORMAL = "normal"
    WARNING = "warning"
    CRITICAL = "critical"
    LIQUIDATION_NEAR = "liquidation_near"
    BREACHED = "breached"


@dataclass(frozen=True, slots=True)
class MaintenanceMarginTier:
    min_notional: Decimal
    max_notional: Decimal
    maintenance_margin_rate: Decimal
    maintenance_amount: Decimal
    max_leverage: Decimal

    def __post_init__(self) -> None:
        for name, value in (
            ("min_notional", self.min_notional),
            ("max_notional", self.max_notional),
            ("maintenance_margin_rate", self.maintenance_margin_rate),
            ("maintenance_amount", self.maintenance_amount),
            ("max_leverage", self.max_leverage),
        ):
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
        if self.min_notional < 0 or self.max_notional <= self.min_notional:
            raise ValueError("invalid maintenance tier notional bounds")
        if not D("0") < self.maintenance_margin_rate < D("1"):
            raise ValueError("maintenance margin rate must be between zero and one")
        if self.maintenance_amount < 0 or self.max_leverage <= 0:
            raise ValueError("maintenance amount and max leverage are invalid")


@dataclass(frozen=True, slots=True)
class LinearContractSpec:
    symbol: str
    quote_currency: str
    contract_multiplier: Decimal
    quantity_step: Decimal
    min_quantity: Decimal
    max_leverage: Decimal
    margin_mode: str = "isolated"

    def __post_init__(self) -> None:
        if not self.symbol.strip() or not self.quote_currency.strip():
            raise ValueError("symbol and quote_currency are required")
        for name, value in (
            ("contract_multiplier", self.contract_multiplier),
            ("quantity_step", self.quantity_step),
            ("min_quantity", self.min_quantity),
            ("max_leverage", self.max_leverage),
        ):
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise ValueError(f"{name} must be a finite positive Decimal")
        if self.margin_mode != "isolated":
            raise ValueError("only isolated margin is supported by this calculator")


@dataclass(frozen=True, slots=True)
class LiquidationAssessment:
    valid: bool
    side: PositionSide
    liquidation_price: Decimal | None
    mark_price: Decimal
    distance_fraction: Decimal | None
    status: LiquidationStatus
    notional: Decimal
    reasons: tuple[str, ...]


def assess_isolated_linear_liquidation(
    *,
    spec: LinearContractSpec,
    tier: MaintenanceMarginTier,
    side: PositionSide,
    quantity: Decimal,
    entry_price: Decimal,
    mark_price: Decimal,
    leverage: Decimal,
    mark_source_timestamp: datetime,
    mark_received_timestamp: datetime,
    symbol: str,
    now: datetime | None = None,
    max_mark_age_seconds: float = 5.0,
    extra_margin: Decimal = D("0"),
    warning_distance: Decimal = D("0.10"),
    critical_distance: Decimal = D("0.05"),
    near_distance: Decimal = D("0.02"),
) -> LiquidationAssessment:
    """Estimate isolated linear liquidation price from an explicit exchange tier.

    maintenance_amount follows the exchange tier's deduction convention:
    maintenance margin = notional * MMR - maintenance_amount.
    Cross margin, inverse contracts, funding debits and exchange-specific
    liquidation fees are deliberately outside this initial model.
    """
    mark_quality = validate_mark_price(
        mark_price=mark_price,
        source_timestamp=mark_source_timestamp,
        received_timestamp=mark_received_timestamp,
        symbol=symbol,
        expected_symbol=spec.symbol,
        now=now,
        max_age_seconds=max_mark_age_seconds,
    )
    if not mark_quality.valid:
        raise ValueError("invalid or stale Mark Price: " + "; ".join(mark_quality.errors))

    values = {
        "quantity": quantity,
        "entry_price": entry_price,
        "mark_price": mark_price,
        "leverage": leverage,
        "extra_margin": extra_margin,
        "warning_distance": warning_distance,
        "critical_distance": critical_distance,
        "near_distance": near_distance,
    }
    for name, value in values.items():
        if not isinstance(value, Decimal) or not value.is_finite():
            raise ValueError(f"{name} must be a finite Decimal")
    if side not in (PositionSide.LONG, PositionSide.SHORT):
        raise ValueError("unsupported position side")
    if quantity < spec.min_quantity or quantity % spec.quantity_step != 0:
        raise ValueError("quantity violates contract minimum or step")
    if min(entry_price, mark_price, leverage) <= 0 or extra_margin < 0:
        raise ValueError("prices and leverage must be positive; extra margin nonnegative")
    if not (D("0") < near_distance <= critical_distance <= warning_distance < D("1")):
        raise ValueError("distance thresholds must satisfy 0 < near <= critical <= warning < 1")
    if leverage > min(spec.max_leverage, tier.max_leverage):
        raise ValueError("leverage exceeds contract or maintenance-tier maximum")

    multiplier = spec.contract_multiplier
    position_units = quantity * multiplier
    notional = quantity * entry_price * multiplier
    if not tier.min_notional <= notional <= tier.max_notional:
        raise ValueError("position notional is outside the supplied maintenance tier")

    initial_margin = notional / leverage + extra_margin
    mmr = tier.maintenance_margin_rate
    deduction = tier.maintenance_amount
    if side == PositionSide.LONG:
        numerator = notional - initial_margin - deduction
        denominator = position_units * (D("1") - mmr)
    else:
        numerator = notional + initial_margin + deduction
        denominator = position_units * (D("1") + mmr)

    if numerator <= 0 or denominator <= 0:
        raise ValueError("margin inputs produce a non-positive liquidation price")
    liquidation_price = numerator / denominator
    if not liquidation_price.is_finite() or liquidation_price <= 0:
        raise ValueError("calculated liquidation price is invalid")

    if side == PositionSide.LONG:
        breached = mark_price <= liquidation_price
    else:
        breached = mark_price >= liquidation_price
    distance = abs(mark_price - liquidation_price) / mark_price
    if breached:
        status = LiquidationStatus.BREACHED
    elif distance <= near_distance:
        status = LiquidationStatus.LIQUIDATION_NEAR
    elif distance <= critical_distance:
        status = LiquidationStatus.CRITICAL
    elif distance <= warning_distance:
        status = LiquidationStatus.WARNING
    else:
        status = LiquidationStatus.NORMAL

    return LiquidationAssessment(
        valid=True,
        side=side,
        liquidation_price=liquidation_price,
        mark_price=mark_price,
        distance_fraction=distance,
        status=status,
        notional=notional,
        reasons=(
            "isolated linear estimate using supplied maintenance tier",
            "funding, liquidation fees and exchange-specific adjustments are excluded",
        ),
    )
