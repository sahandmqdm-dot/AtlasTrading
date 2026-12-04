from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from atlas.trading.models import Direction
from atlas.trading.risk import estimate_liquidation_price


@dataclass(frozen=True, slots=True)
class FuturesStressScenario:
    name: str
    price_shock_pct: float
    cumulative_funding_rate: float = 0.0
    slippage_pct: float = 0.0
    liquidity_multiplier: float = 1.0


@dataclass(frozen=True, slots=True)
class FuturesStressResult:
    scenario: str
    entry_price: float
    initial_mark: float
    stressed_mark: float
    quantity: float
    notional: float
    initial_margin: float
    gross_pnl: float
    funding_cost: float
    estimated_fees: float
    estimated_slippage_cost: float
    stressed_margin_equity: float
    estimated_liquidation_price: float
    liquidation_breached: bool
    loss_pct_initial_margin: float


DEFAULT_FUTURES_STRESS_SCENARIOS = (
    FuturesStressScenario("down_gap_5pct", -5.0, 0.0005, 0.10, 2.0),
    FuturesStressScenario("down_gap_10pct", -10.0, 0.0010, 0.25, 3.0),
    FuturesStressScenario("down_gap_20pct", -20.0, 0.0020, 0.50, 5.0),
    FuturesStressScenario("up_gap_5pct", 5.0, 0.0005, 0.10, 2.0),
    FuturesStressScenario("up_gap_10pct", 10.0, 0.0010, 0.25, 3.0),
    FuturesStressScenario("up_gap_20pct", 20.0, 0.0020, 0.50, 5.0),
    FuturesStressScenario("funding_spike", 0.0, 0.0050, 0.20, 2.0),
    FuturesStressScenario("positive_funding_income", 0.0, -0.0010, 0.10, 1.5),
    FuturesStressScenario("liquidity_drought", 0.0, 0.0010, 1.0, 5.0),
)


def _finite_positive(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and isfinite(float(value))
        and float(value) > 0
    )


def run_futures_stress(
    scenario: FuturesStressScenario,
    *,
    direction: Direction,
    entry_price: float,
    mark_price: float,
    quantity: float,
    leverage: float,
    maintenance_margin_rate: float,
    fee_rate: float = 0.0005,
) -> FuturesStressResult:
    """Estimate isolated-linear position sensitivity; not an exchange liquidation simulator."""
    if (
        not isinstance(scenario, FuturesStressScenario)
        or not isinstance(scenario.name, str)
        or not scenario.name.strip()
    ):
        raise ValueError("Stress scenario must have a non-empty name")
    if not isinstance(direction, Direction):
        raise ValueError("Direction must be LONG or SHORT")
    for name, value in (
        ("entry_price", entry_price),
        ("mark_price", mark_price),
        ("quantity", quantity),
        ("leverage", leverage),
    ):
        if not _finite_positive(value):
            raise ValueError(f"{name} must be finite and positive")
    if not 1 <= float(leverage) <= 100:
        raise ValueError("leverage must be in [1, 100]")
    if (
        isinstance(maintenance_margin_rate, bool)
        or not isinstance(maintenance_margin_rate, (int, float))
        or not isfinite(float(maintenance_margin_rate))
        or not 0 <= float(maintenance_margin_rate) < 0.1
    ):
        raise ValueError("maintenance_margin_rate must be finite and in [0, 0.1)")
    if (
        isinstance(fee_rate, bool)
        or not isinstance(fee_rate, (int, float))
        or not isfinite(float(fee_rate))
        or not 0 <= float(fee_rate) < 0.1
    ):
        raise ValueError("fee_rate must be finite and in [0, 0.1)")
    scenario_values = (
        scenario.price_shock_pct,
        scenario.cumulative_funding_rate,
        scenario.slippage_pct,
        scenario.liquidity_multiplier,
    )
    if any(
        isinstance(x, bool) or not isinstance(x, (int, float)) or not isfinite(float(x))
        for x in scenario_values
    ):
        raise ValueError("Stress scenario values must be finite numbers")
    if scenario.price_shock_pct <= -100:
        raise ValueError("price shock must be greater than -100%")
    if scenario.slippage_pct < 0 or scenario.liquidity_multiplier <= 0:
        raise ValueError("slippage must be non-negative and liquidity multiplier positive")

    entry, mark, qty = float(entry_price), float(mark_price), float(quantity)
    notional = entry * qty
    initial_margin = notional / float(leverage)
    stressed_mark = mark * (1 + float(scenario.price_shock_pct) / 100)
    gross_pnl = (
        (stressed_mark - entry) * qty
        if direction == Direction.LONG
        else (entry - stressed_mark) * qty
    )
    funding_cost = notional * float(scenario.cumulative_funding_rate)
    adverse_slip_rate = float(scenario.slippage_pct) / 100 * float(scenario.liquidity_multiplier)
    if not isfinite(adverse_slip_rate) or adverse_slip_rate >= 1:
        raise ValueError("effective slippage must be finite and below 100%")
    stressed_exit = stressed_mark * (
        1 - adverse_slip_rate if direction == Direction.LONG else 1 + adverse_slip_rate
    )
    estimated_fees = (entry + stressed_exit) * qty * float(fee_rate)
    estimated_slippage_cost = abs(stressed_exit - stressed_mark) * qty
    margin_equity = (
        initial_margin + gross_pnl - funding_cost - estimated_fees - estimated_slippage_cost
    )
    liquidation_price = estimate_liquidation_price(
        direction,
        entry,
        leverage=float(leverage),
        maintenance_margin_rate=float(maintenance_margin_rate),
    )
    liquidation_breached = (
        stressed_mark <= liquidation_price
        if direction == Direction.LONG
        else stressed_mark >= liquidation_price
    )
    loss_pct = max(0.0, initial_margin - margin_equity) / initial_margin * 100
    calculated_values = (
        notional,
        initial_margin,
        stressed_mark,
        gross_pnl,
        funding_cost,
        estimated_fees,
        estimated_slippage_cost,
        margin_equity,
        liquidation_price,
        loss_pct,
    )
    if any(not isfinite(value) for value in calculated_values):
        raise ValueError("stress calculation overflowed or produced non-finite values")
    return FuturesStressResult(
        scenario.name,
        entry,
        mark,
        stressed_mark,
        qty,
        notional,
        initial_margin,
        gross_pnl,
        funding_cost,
        estimated_fees,
        estimated_slippage_cost,
        margin_equity,
        liquidation_price,
        liquidation_breached,
        loss_pct,
    )
