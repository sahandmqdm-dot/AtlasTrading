import pytest

from atlas.backtesting.stress import (
    DEFAULT_FUTURES_STRESS_SCENARIOS,
    FuturesStressScenario,
    run_futures_stress,
)
from atlas.trading.models import Direction


def test_stress_scenario_models_price_gap_funding_fees_and_slippage():
    scenario = FuturesStressScenario("gap", -8, 0.002, 0.3, 2.0)
    result = run_futures_stress(
        scenario,
        direction=Direction.LONG,
        entry_price=100,
        mark_price=100,
        quantity=2,
        leverage=5,
        maintenance_margin_rate=0.005,
    )
    assert result.stressed_mark == pytest.approx(92)
    assert result.gross_pnl == pytest.approx(-16)
    assert result.funding_cost == pytest.approx(0.4)
    assert result.estimated_fees > 0
    assert result.estimated_slippage_cost > 0
    assert result.stressed_margin_equity < result.initial_margin
    assert result.loss_pct_initial_margin > 0


def test_stress_scenario_flags_estimated_liquidation_crossing():
    result = run_futures_stress(
        FuturesStressScenario("liquidation", -12),
        direction=Direction.LONG,
        entry_price=100,
        mark_price=100,
        quantity=1,
        leverage=10,
        maintenance_margin_rate=0.005,
    )
    assert result.liquidation_breached is True


def test_stress_scenario_short_direction_adverse_move():
    result = run_futures_stress(
        FuturesStressScenario("short squeeze", 15),
        direction=Direction.SHORT,
        entry_price=100,
        mark_price=100,
        quantity=1,
        leverage=10,
        maintenance_margin_rate=0.005,
    )
    assert result.gross_pnl == pytest.approx(-15)
    assert result.liquidation_breached is True


def test_stress_scenario_rejects_invalid_inputs():
    with pytest.raises(ValueError, match="price shock"):
        run_futures_stress(
            FuturesStressScenario("invalid", -100),
            direction=Direction.LONG,
            entry_price=100,
            mark_price=100,
            quantity=1,
            leverage=2,
            maintenance_margin_rate=0.005,
        )


def test_default_stress_suite_has_multiple_distinct_scenarios():
    assert len(DEFAULT_FUTURES_STRESS_SCENARIOS) >= 8
    assert any(scenario.price_shock_pct > 0 for scenario in DEFAULT_FUTURES_STRESS_SCENARIOS)
    assert any(scenario.price_shock_pct < 0 for scenario in DEFAULT_FUTURES_STRESS_SCENARIOS)
    assert len({scenario.name for scenario in DEFAULT_FUTURES_STRESS_SCENARIOS}) == len(
        DEFAULT_FUTURES_STRESS_SCENARIOS
    )


def test_stress_rejects_effective_slippage_at_or_above_full_price():
    with pytest.raises(ValueError, match="below 100%"):
        run_futures_stress(
            FuturesStressScenario("bad liquidity", 0, 0, 20, 5),
            direction=Direction.LONG,
            entry_price=100,
            mark_price=100,
            quantity=1,
            leverage=2,
            maintenance_margin_rate=0.005,
        )


def test_stress_rejects_numeric_overflow_in_result():
    with pytest.raises(ValueError, match="overflowed"):
        run_futures_stress(
            FuturesStressScenario("overflow", 0),
            direction=Direction.LONG,
            entry_price=1e308,
            mark_price=1e308,
            quantity=1e308,
            leverage=2,
            maintenance_margin_rate=0.005,
        )
