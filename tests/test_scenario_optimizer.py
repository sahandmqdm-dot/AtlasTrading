from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV
from atlas.trading.models import Direction
from atlas.trading.scenario_optimizer import (
    DraftScenario,
    ScenarioOptimizationConfig,
    optimize_short_scenarios,
)


def make_hourly(n=120):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = []
    for i in range(n):
        close = 800 - i * 0.2
        rows.append(
            OHLCV(
                start + timedelta(hours=i),
                Decimal(str(close - 0.5)),
                Decimal(str(close + 2)),
                Decimal(str(close - 2)),
                Decimal(str(close)),
                Decimal("1000"),
                "ZEC/USDT",
                "1h",
                "fixture",
            )
        )
    return rows


def draft():
    return DraftScenario("ZEC/USDT", "1h", Direction.SHORT, 756, 768.09, 731.81)


def run(rows=None, **kwargs):
    return optimize_short_scenarios(
        draft(),
        rows or make_hourly(),
        resistance_zone=(780, 800),
        support_levels=(750, 731, 703),
        data_valid=True,
        **kwargs,
    )


def test_benchmark_builds_three_conditional_short_scenarios_and_cost_aware_size():
    report = run()
    assert report.data_status == "PASS"
    assert report.authorization == "WAIT"
    assert report.atr > 0
    assert report.swing_high > 0
    assert [item.name for item in report.scenarios] == ["AGGRESSIVE", "PULLBACK", "BREAKDOWN"]
    pullback = report.scenarios[1]
    assert pullback.entry == 790
    assert pullback.stop_loss > 800
    assert pullback.quantity > 0
    assert pullback.estimated_loss_quote <= 50.01
    assert pullback.weighted_rr > 0


def test_invalid_data_quality_is_a_hard_block():
    with pytest.raises(ValueError, match="data quality"):
        optimize_short_scenarios(
            draft(),
            make_hourly(),
            resistance_zone=(780, 800),
            support_levels=(750, 731, 703),
            data_valid=False,
        )


def test_wrong_direction_and_timeframe_are_rejected():
    long_draft = DraftScenario("ZEC/USDT", "1h", Direction.LONG, 756, 740, 800)
    with pytest.raises(ValueError, match="SHORT"):
        optimize_short_scenarios(
            long_draft,
            make_hourly(),
            resistance_zone=(780, 800),
            support_levels=(750, 731, 703),
            data_valid=True,
        )
    bad_rows = [
        OHLCV(
            row.timestamp,
            row.open,
            row.high,
            row.low,
            row.close,
            row.volume,
            row.symbol,
            "15m",
            row.source,
        )
        for row in make_hourly()
    ]
    with pytest.raises(ValueError, match="timeframe"):
        run(bad_rows)


def test_duplicate_timestamps_and_large_gaps_are_rejected():
    rows = make_hourly()
    with pytest.raises(ValueError, match="Duplicate"):
        run(rows + [rows[-1]])
    rows = make_hourly()
    last = rows[-1]
    rows[-1] = OHLCV(
        last.timestamp + timedelta(hours=4),
        last.open,
        last.high,
        last.low,
        last.close,
        last.volume,
        last.symbol,
        last.timeframe,
        last.source,
    )
    with pytest.raises(ValueError, match="gap"):
        run(rows)


def test_invalid_support_order_or_nonpositive_prices_are_rejected():
    with pytest.raises(ValueError, match="descending"):
        optimize_short_scenarios(
            draft(),
            make_hourly(),
            resistance_zone=(780, 800),
            support_levels=(731, 750, 703),
            data_valid=True,
        )
    with pytest.raises(ValueError, match="positive"):
        optimize_short_scenarios(
            draft(),
            make_hourly(),
            resistance_zone=(780, 800),
            support_levels=(750, 0, 703),
            data_valid=True,
        )


def test_risk_budget_and_costs_are_configurable():
    cfg = ScenarioOptimizationConfig(account_equity=20_000, risk_pct=0.25)
    report = run(config=cfg)
    assert report.scenarios[1].estimated_loss_quote <= 50.01
    assert report.scenarios[1].estimated_cost_quote > 0
