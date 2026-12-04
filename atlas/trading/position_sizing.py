"""Risk-budget position sizing for linear futures research and paper trading.

This module is a calculator only: it does not read an account, set leverage,
or submit orders. Callers must supply equity and conservative execution costs.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from atlas.trading.models import Direction


@dataclass(frozen=True, slots=True)
class FuturesPositionSize:
    quantity: float
    quote_notional: float
    risk_budget_quote: float
    estimated_loss_at_stop_quote: float
    estimated_round_trip_cost_quote: float
    effective_risk_pct: float
    capped_by_max_exposure: bool


def calculate_futures_position_size(
    direction: Direction,
    entry_price: float,
    stop_loss: float,
    *,
    account_equity: float,
    risk_pct: float = 0.5,
    max_leverage: float = 1.0,
    fee_rate_per_side: float = 0.0005,
    slippage_rate_per_side: float = 0.0005,
    max_quote_notional: float | None = None,
) -> FuturesPositionSize:
    """Size a linear position from stop distance, costs, and exposure caps.

    Risk budget is a percentage of caller-supplied equity. Estimated stop loss
    includes price movement to the stop plus round-trip fees and slippage.
    The leverage input is an exposure ceiling, not a recommendation to borrow.
    """
    if not isinstance(direction, Direction):
        raise ValueError("direction must be a Direction")
    values = (
        entry_price,
        stop_loss,
        account_equity,
        risk_pct,
        max_leverage,
        fee_rate_per_side,
        slippage_rate_per_side,
    )
    if any(
        isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(float(v))
        for v in values
    ):
        raise ValueError("sizing inputs must be finite numeric values")
    if entry_price <= 0 or account_equity <= 0:
        raise ValueError("entry price and account equity must be positive")
    if direction == Direction.LONG and not 0 < stop_loss < entry_price:
        raise ValueError("LONG stop-loss must be below entry")
    if direction == Direction.SHORT and stop_loss <= entry_price:
        raise ValueError("SHORT stop-loss must be above entry")
    if not 0 < risk_pct <= 5:
        raise ValueError("risk_pct must be in (0, 5]")
    if not 1 <= max_leverage <= 100:
        raise ValueError("max_leverage must be in [1, 100]")
    if not 0 <= fee_rate_per_side < 0.1 or not 0 <= slippage_rate_per_side < 0.1:
        raise ValueError("fee and slippage rates must be in [0, 0.1)")
    if max_quote_notional is not None and (
        isinstance(max_quote_notional, bool)
        or not isinstance(max_quote_notional, (int, float))
        or not isfinite(float(max_quote_notional))
        or max_quote_notional <= 0
    ):
        raise ValueError("max_quote_notional must be finite and positive")

    stop_distance = abs(entry_price - stop_loss)
    round_trip_cost_per_unit = entry_price * 2 * (fee_rate_per_side + slippage_rate_per_side)
    risk_per_unit = stop_distance + round_trip_cost_per_unit
    if not isfinite(risk_per_unit) or risk_per_unit <= 0:
        raise ValueError("risk per unit is invalid")

    risk_budget = account_equity * risk_pct / 100
    raw_quantity = risk_budget / risk_per_unit
    exposure_cap = account_equity * max_leverage
    if max_quote_notional is not None:
        exposure_cap = min(exposure_cap, float(max_quote_notional))
    capped_notional = min(raw_quantity * entry_price, exposure_cap)
    quantity = capped_notional / entry_price
    stop_loss_cost = quantity * stop_distance
    round_trip_cost = quantity * round_trip_cost_per_unit
    total_loss = stop_loss_cost + round_trip_cost
    return FuturesPositionSize(
        quantity=quantity,
        quote_notional=capped_notional,
        risk_budget_quote=risk_budget,
        estimated_loss_at_stop_quote=total_loss,
        estimated_round_trip_cost_quote=round_trip_cost,
        effective_risk_pct=total_loss / account_equity * 100,
        capped_by_max_exposure=capped_notional < raw_quantity * entry_price,
    )
