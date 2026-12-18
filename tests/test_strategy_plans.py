from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV
from atlas.trading.models import Direction, RiskParameters
from atlas.trading.strategy_plans import build_futures_scenarios


def make_candles(n=120, slope=0.25):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = []
    for i in range(n):
        close = 100 + slope * i
        rows.append(
            OHLCV(
                start + timedelta(minutes=15 * i),
                Decimal(str(close - 0.1)),
                Decimal(str(close + 0.4)),
                Decimal(str(close - 0.4)),
                Decimal(str(close)),
                Decimal("1000"),
                "BTC-USDT-SWAP",
                "15m",
                "okx",
            )
        )
    return rows


def test_both_scenario_brackets_are_computed_even_without_consensus_signal():
    plans = build_futures_scenarios(make_candles())
    assert plans.long.side == Direction.LONG
    assert plans.short.side == Direction.SHORT
    assert plans.long.entry == plans.short.entry
    assert plans.long.stop_loss < plans.long.entry < plans.long.take_profit_2
    assert plans.short.take_profit_2 < plans.short.entry < plans.short.stop_loss
    assert plans.long.quantity == pytest.approx(100 / plans.long.entry)
    assert plans.long.risk_quote == pytest.approx(100 * plans.long.stop_distance / plans.long.entry)
    assert plans.setup_status == "READY"
    assert plans.candidate == Direction.LONG


def test_scenario_brackets_use_configured_stop_and_rr():
    parameters = RiskParameters(
        atr_multiple_stop=2.0, reward_risk_ratio=3.0, fixed_quote_notional=250
    )
    plans = build_futures_scenarios(make_candles(), parameters=parameters)
    assert plans.long.stop_distance == pytest.approx(plans.long.atr * 2)
    assert (
        plans.long.take_profit_2 - plans.long.entry
    ) / plans.long.stop_distance == pytest.approx(3)
    assert plans.short.notional == 250


def test_invalid_data_quality_blocks_scenario_calculation():
    with pytest.raises(ValueError, match="data-quality"):
        build_futures_scenarios(make_candles(), data_valid=False)


def test_insufficient_history_is_rejected():
    with pytest.raises(ValueError, match="60 candles"):
        build_futures_scenarios(make_candles(59))


def test_malformed_ohlc_is_rejected():
    rows = make_candles()
    bad = rows[-1]
    rows[-1] = OHLCV(
        bad.timestamp,
        bad.open,
        bad.high,
        bad.low,
        bad.close,
        Decimal("-1"),
        bad.symbol,
        bad.timeframe,
        bad.source,
    )
    with pytest.raises(ValueError, match="volume"):
        build_futures_scenarios(rows)


def test_flat_market_does_not_force_setup_candidate():
    rows = make_candles()
    start = rows[0].timestamp
    flat = []
    for i in range(len(rows)):
        flat.append(
            OHLCV(
                start + timedelta(minutes=15 * i),
                Decimal("100"),
                Decimal("100.1"),
                Decimal("99.9"),
                Decimal("100"),
                Decimal("100"),
                "BTC-USDT-SWAP",
                "15m",
                "okx",
            )
        )
    plans = build_futures_scenarios(flat)
    assert plans.candidate is None
    assert plans.setup_status == "NO_SETUP"
    assert plans.long.status == "SCENARIO_ONLY"
    assert plans.short.status == "SCENARIO_ONLY"
