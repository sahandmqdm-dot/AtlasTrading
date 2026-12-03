"""Fail-closed, exchange-agnostic paper position sizing and portfolio risk checks."""
from __future__ import annotations
from dataclasses import dataclass
from decimal import Decimal

D = Decimal

@dataclass(frozen=True, slots=True)
class SizingPlan:
    approved: bool
    quantity: Decimal
    notional: Decimal
    estimated_costs: Decimal
    risk_amount: Decimal
    reasons: tuple[str, ...]

def _positive(name: str, value: Decimal) -> None:
    if not value.is_finite() or value <= 0:
        raise ValueError(f"{name} must be finite and positive")

def size_position(*, equity: Decimal, entry: Decimal, stop: Decimal,
                 risk_fraction: Decimal = D("0.005"), max_leverage: Decimal = D("2"),
                 fee_rate: Decimal = D("0.0006"), slippage_rate: Decimal = D("0.0005"),
                 contract_multiplier: Decimal = D("1"), max_notional_fraction: Decimal = D("0.20")) -> SizingPlan:
    """Return a paper sizing plan. Risk is stop-loss distance plus estimated entry/exit friction."""
    for name,val in (("equity",equity),("entry",entry),("stop",stop),("max_leverage",max_leverage),("contract_multiplier",contract_multiplier)):
        _positive(name,val)
    if not risk_fraction.is_finite() or not D("0") < risk_fraction <= D("0.02"):
        raise ValueError("risk_fraction must be >0 and <=2%")
    if not D("0") <= fee_rate < D("0.05") or not D("0") <= slippage_rate < D("0.05"):
        raise ValueError("fee/slippage rates out of range")
    if not D("0") < max_notional_fraction <= D("1"):
        raise ValueError("max_notional_fraction must be in (0,1]")
    is_long = stop < entry
    is_short = stop > entry
    if not (is_long or is_short):
        return SizingPlan(False,D("0"),D("0"),D("0"),D("0"),("stop equals entry",))
    distance = abs(entry-stop)
    unit_loss = distance * contract_multiplier + entry * contract_multiplier * (fee_rate*2 + slippage_rate*2)
    if unit_loss <= 0 or not unit_loss.is_finite():
        return SizingPlan(False,D("0"),D("0"),D("0"),D("0"),("invalid unit risk",))
    budget = equity * risk_fraction
    raw_qty = budget / unit_loss
    max_notional = equity * max_notional_fraction * max_leverage
    cap_qty = max_notional / (entry * contract_multiplier)
    qty = min(raw_qty, cap_qty)
    notional = qty * entry * contract_multiplier
    costs = qty * entry * contract_multiplier * (fee_rate*2 + slippage_rate*2)
    risk = qty * unit_loss
    reasons = ("paper sizing only; no order is submitted",)
    return SizingPlan(qty>0,qty,notional,costs,risk,reasons)

@dataclass(frozen=True, slots=True)
class PortfolioRisk:
    approved: bool
    projected_risk_fraction: Decimal
    reasons: tuple[str,...]

def check_portfolio_risk(*, equity: Decimal, existing_risk: Decimal, proposed_risk: Decimal,
                         max_total_risk_fraction: Decimal = D("0.03"), max_drawdown_fraction: Decimal = D("0.15"),
                         current_drawdown_fraction: Decimal = D("0")) -> PortfolioRisk:
    _positive("equity",equity)
    for name,val in (("existing_risk",existing_risk),("proposed_risk",proposed_risk),("max_total_risk_fraction",max_total_risk_fraction),("max_drawdown_fraction",max_drawdown_fraction),("current_drawdown_fraction",current_drawdown_fraction)):
        if not val.is_finite() or val < 0: raise ValueError(f"{name} must be finite and nonnegative")
    reasons=[]
    total_fraction=(existing_risk+proposed_risk)/equity
    if total_fraction > max_total_risk_fraction: reasons.append("portfolio risk budget exceeded")
    if current_drawdown_fraction >= max_drawdown_fraction: reasons.append("drawdown halt threshold reached")
    return PortfolioRisk(not reasons,total_fraction,tuple(reasons))

@dataclass(frozen=True, slots=True)
class FuturesSizingPlan:
    """Risk result explicitly carries the mark-price validation decision."""

    approved: bool
    sizing: SizingPlan | None
    mark_quality: object
    reasons: tuple[str, ...]


def size_futures_position(
    *,
    equity: Decimal,
    entry: Decimal,
    stop: Decimal,
    mark_price: Decimal | None,
    mark_source_timestamp,
    mark_received_timestamp,
    symbol: str,
    expected_symbol: str,
    now=None,
    max_mark_age_seconds: float = 5.0,
    **sizing_options,
) -> FuturesSizingPlan:
    """Fail closed unless a fresh, correctly-scoped exchange Mark Price is present.

    Mark Price is a mandatory risk reference, never silently replaced with last/trade price.
    """
    from atlas.market_data.futures_quality import validate_mark_price

    quality = validate_mark_price(
        mark_price=mark_price,
        source_timestamp=mark_source_timestamp,
        received_timestamp=mark_received_timestamp,
        symbol=symbol,
        expected_symbol=expected_symbol,
        now=now,
        max_age_seconds=max_mark_age_seconds,
    )
    if not quality.valid:
        return FuturesSizingPlan(
            approved=False,
            sizing=None,
            mark_quality=quality,
            reasons=("Futures risk sizing blocked: invalid Mark Price",) + quality.errors,
        )
    sizing = size_position(
        equity=equity,
        entry=entry,
        stop=stop,
        **sizing_options,
    )
    return FuturesSizingPlan(
        approved=sizing.approved,
        sizing=sizing,
        mark_quality=quality,
        reasons=sizing.reasons,
    )

