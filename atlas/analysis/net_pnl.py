"""Fee-, slippage-, and funding-aware trade PnL calculations.

ForecastOutcome remains a price-direction label. This module is a separate
execution-cost layer and does not submit orders or assume a fill occurred.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Iterable

from atlas.analysis.forecast_ledger import ForecastDirection

D = Decimal


def _aware(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _positive(name: str, value: Decimal) -> None:
    if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
        raise ValueError(f"{name} must be a finite positive Decimal")


def _rate(name: str, value: Decimal, *, signed: bool = False) -> None:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")
    lower = D("-1") if signed else D("0")
    if not lower <= value < D("0.05"):
        raise ValueError(f"{name} is outside the supported range")


@dataclass(frozen=True, slots=True)
class FundingEvent:
    """One realized funding settlement; positive rate means longs pay shorts."""

    timestamp: datetime
    rate: Decimal
    mark_price: Decimal

    def __post_init__(self) -> None:
        _aware("timestamp", self.timestamp)
        _rate("funding rate", self.rate, signed=True)
        _positive("mark_price", self.mark_price)


@dataclass(frozen=True, slots=True)
class ExecutionCostModel:
    """Explicit per-side fee and adverse-slippage assumptions."""

    entry_fee_rate: Decimal = D("0.0006")
    exit_fee_rate: Decimal = D("0.0006")
    entry_slippage_rate: Decimal = D("0.0005")
    exit_slippage_rate: Decimal = D("0.0005")

    def __post_init__(self) -> None:
        for name in (
            "entry_fee_rate", "exit_fee_rate",
            "entry_slippage_rate", "exit_slippage_rate",
        ):
            _rate(name, getattr(self, name))


@dataclass(frozen=True, slots=True)
class NetTradePnL:
    gross_pnl: Decimal
    entry_fee: Decimal
    exit_fee: Decimal
    entry_slippage_cost: Decimal
    exit_slippage_cost: Decimal
    funding_cashflow: Decimal
    total_costs: Decimal
    net_pnl: Decimal
    return_on_entry_notional_pct: Decimal
    funding_event_count: int


def calculate_net_trade_pnl(
    *,
    direction: ForecastDirection,
    quantity: Decimal,
    entry_price: Decimal,
    exit_price: Decimal,
    contract_multiplier: Decimal = D("1"),
    opened_at: datetime,
    closed_at: datetime,
    funding_events: Iterable[FundingEvent] = (),
    cost_model: ExecutionCostModel = ExecutionCostModel(),
) -> NetTradePnL:
    """Calculate realized-style PnL using supplied prices and actual funding events.

    Funding events are included for the half-open holding interval
    [opened_at, closed_at). A positive funding rate is a cash outflow for LONG
    and an inflow for SHORT. Slippage is modeled conservatively as a percentage
    of reference notional on both entry and exit, not as a fabricated fill price.
    """
    if not isinstance(direction, ForecastDirection):
        raise TypeError("direction must be ForecastDirection")
    for name, value in (
        ("quantity", quantity), ("entry_price", entry_price),
        ("exit_price", exit_price), ("contract_multiplier", contract_multiplier),
    ):
        _positive(name, value)
    _aware("opened_at", opened_at)
    _aware("closed_at", closed_at)
    if closed_at <= opened_at:
        raise ValueError("closed_at must be later than opened_at")
    if not isinstance(cost_model, ExecutionCostModel):
        raise TypeError("cost_model must be ExecutionCostModel")

    entry_notional = quantity * entry_price * contract_multiplier
    exit_notional = quantity * exit_price * contract_multiplier
    sign = D("1") if direction == ForecastDirection.LONG else D("-1")
    gross = (exit_price - entry_price) * quantity * contract_multiplier * sign

    entry_fee = entry_notional * cost_model.entry_fee_rate
    exit_fee = exit_notional * cost_model.exit_fee_rate
    entry_slippage = entry_notional * cost_model.entry_slippage_rate
    exit_slippage = exit_notional * cost_model.exit_slippage_rate

    events = list(funding_events)
    if any(not isinstance(event, FundingEvent) for event in events):
        raise TypeError("funding_events must contain FundingEvent instances")
    timestamps = [event.timestamp for event in events]
    if len(set(timestamps)) != len(timestamps):
        raise ValueError("duplicate funding event timestamp")
    funding_cashflow = D("0")
    included = 0
    for event in events:
        if opened_at <= event.timestamp < closed_at:
            # Positive rate: LONG pays; SHORT receives. Negative rate reverses this.
            payment = quantity * contract_multiplier * event.mark_price * event.rate
            funding_cashflow -= payment * sign
            included += 1

    total_costs = entry_fee + exit_fee + entry_slippage + exit_slippage
    net = gross - total_costs + funding_cashflow
    return NetTradePnL(
        gross_pnl=gross,
        entry_fee=entry_fee,
        exit_fee=exit_fee,
        entry_slippage_cost=entry_slippage,
        exit_slippage_cost=exit_slippage,
        funding_cashflow=funding_cashflow,
        total_costs=total_costs,
        net_pnl=net,
        return_on_entry_notional_pct=(net / entry_notional) * D("100"),
        funding_event_count=included,
    )
