from dataclasses import replace
from decimal import Decimal

from test_trading_system import candles

from atlas.backtesting.agent_replay import run_agent_replay


def test_agent_replay_runs_all_fifteen_specialists_on_candles():
    rows = candles("up", 180)
    report = run_agent_replay(rows)
    assert report.specialists_count == 15
    assert report.evaluated_candles > 0
    assert report.total_candles == 180
    assert (
        report.long_consensus + report.short_consensus + report.hold_or_veto
        == report.evaluated_candles
    )
    assert report.backtest.trade_count >= 0


def test_agent_replay_accepts_decimal_ohlcv_prices_without_mixed_numeric_errors():
    rows = [
        replace(
            candle,
            open=Decimal(str(candle.open)),
            high=Decimal(str(candle.high)),
            low=Decimal(str(candle.low)),
            close=Decimal(str(candle.close)),
            volume=Decimal(str(candle.volume)),
        )
        for candle in candles("up", 180)
    ]

    report = run_agent_replay(rows)

    assert report.total_candles == 180
    assert report.evaluated_candles > 0


def test_agent_replay_rejects_duplicate_timestamps():
    rows = candles("up", 180)
    rows[1] = rows[0]
    try:
        run_agent_replay(rows)
    except ValueError as exc:
        assert "Duplicate" in str(exc)
    else:
        raise AssertionError("duplicate timestamps should be rejected")


def test_agent_replay_builds_out_of_sample_performance_matrix():
    report = run_agent_replay(candles("up", 180), performance_horizon_candles=5)
    matrix = report.performance_matrix
    assert matrix is not None
    assert report.performance_horizon_candles == 5
    assert matrix.total_observations > 0
    assert all(row.samples > 0 for row in matrix.rows)
    assert all(
        row.eligible_for_weighting == (row.samples >= matrix.minimum_samples) for row in matrix.rows
    )
    assert "not applied" in matrix.scope


def test_agent_replay_rejects_invalid_performance_horizon():
    import pytest

    rows = candles("up", 180)
    with pytest.raises(ValueError, match="positive integer"):
        run_agent_replay(rows, performance_horizon_candles=0)
    with pytest.raises(ValueError, match="positive integer"):
        run_agent_replay(rows, performance_horizon_candles=True)


def test_agent_replay_performance_horizon_is_configurable():
    rows = candles("up", 180)
    short = run_agent_replay(rows, performance_horizon_candles=2)
    long = run_agent_replay(rows, performance_horizon_candles=8)
    assert short.performance_horizon_candles == 2
    assert long.performance_horizon_candles == 8
    assert short.performance_matrix is not None
    assert long.performance_matrix is not None
