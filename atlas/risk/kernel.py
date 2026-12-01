"""Fail-closed, exchange-agnostic paper position sizing and portfolio risk checks."""
from __future__ import annotations
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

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
