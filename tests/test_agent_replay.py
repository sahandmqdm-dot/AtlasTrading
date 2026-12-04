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
    assert report.regime_reliability is not None
    assert report.regime_reliability.automatic_weight_changes is False
    assert report.account_drawdown_valid is False
    assert "not a valid account-equity drawdown" in report.drawdown_basis
    assert len({row.agent for row in report.coverage_rows}) == 15
    for agent in {row.agent for row in report.coverage_rows}:
        agent_rows = [row for row in report.coverage_rows if row.agent == agent]
        assert sum(row.evaluated for row in agent_rows) == report.evaluated_candles
        assert all(
            row.directional_predictions + row.holds + row.vetoes + row.ineligible == row.evaluated
            for row in agent_rows
        )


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


def test_replay_strict_execution_cost_gate_fails_closed_without_quotes():
    rows = candles("up", 180)
    report = run_agent_replay(
        rows,
        order_book_snapshots=[],
        execution_source="bitget_linear",
        require_observed_execution_costs=True,
    )
    assert report.execution_cost_status == "INSUFFICIENT_DATA"
    assert report.execution_cost_promotion_eligible is False
    if report.backtest.trade_count:
        assert report.missing_execution_quote_timestamps


def test_replay_uses_exact_timestamp_top_of_book_fills_when_available():
    rows = candles("up", 180)
    quotes = []
    from datetime import timedelta
    for candle in rows:
        mid = float(candle.close)
        bid, ask = mid * 0.9999, mid * 1.0001
        quotes.append({
            "timestamp": candle.timestamp - timedelta(seconds=30),
            "best_bid": bid,
            "best_ask": ask,
            "bid_size": 1_000_000.0,
            "ask_size": 1_000_000.0,
            "mid_price": (bid + ask) / 2,
            "spread_bps": (ask - bid) / ((ask + bid) / 2) * 10_000,
            "source": "bitget_linear",
        })
    report = run_agent_replay(
        rows,
        order_book_snapshots=quotes,
        execution_source="bitget_linear",
        require_observed_execution_costs=True,
        execution_quote_max_age_seconds=60,
    )
    assert report.execution_cost_status == "OBSERVED_TOP_OF_BOOK"
    assert report.execution_cost_promotion_eligible is True
    assert report.observed_execution_quotes >= report.backtest.trade_count
    assert not report.missing_execution_quote_timestamps



def test_replay_never_uses_future_execution_quotes():
    from datetime import timedelta

    rows = candles("up", 180)
    quotes = []
    for candle in rows:
        mid = float(candle.close)
        bid, ask = mid * 0.9999, mid * 1.0001
        quotes.append({
            "timestamp": candle.timestamp + timedelta(seconds=30),
            "best_bid": bid, "best_ask": ask,
            "bid_size": 1_000_000.0, "ask_size": 1_000_000.0,
            "mid_price": (bid + ask) / 2,
            "spread_bps": (ask - bid) / ((ask + bid) / 2) * 10_000,
            "source": "bitget_linear",
        })
    report = run_agent_replay(
        rows, order_book_snapshots=quotes, execution_source="bitget_linear",
        require_observed_execution_costs=True, execution_quote_max_age_seconds=60,
    )
    assert report.execution_cost_status == "INSUFFICIENT_DATA"
    assert report.execution_cost_promotion_eligible is False
    assert report.missing_execution_quote_timestamps


def test_replay_l2_depth_sweep_uses_vwap_and_reports_market_impact():
    from datetime import timedelta

    rows = candles("up", 180)
    quotes, l2 = [], []
    for candle in rows:
        mid = float(candle.close)
        bid, ask = mid * 0.9999, mid * 1.0001
        stamp = candle.timestamp - timedelta(seconds=30)
        quotes.append({
            "timestamp": stamp, "best_bid": bid, "best_ask": ask,
            "bid_size": 1_000_000.0, "ask_size": 1_000_000.0,
            "mid_price": (bid + ask) / 2,
            "spread_bps": (ask - bid) / ((ask + bid) / 2) * 10_000,
            "source": "bitget_linear",
        })
        l2.append({
            "timestamp": stamp, "source": "bitget_linear",
            "bids": [[bid, 0.01], [bid * 0.999, 1000.0]],
            "asks": [[ask, 0.01], [ask * 1.001, 1000.0]],
        })
    report = run_agent_replay(
        rows, order_book_snapshots=quotes, order_book_l2_snapshots=l2,
        execution_source="bitget_linear", require_observed_execution_costs=True,
        require_l2_execution_costs=True, execution_quote_max_age_seconds=60,
    )
    assert report.l2_execution_cost_status == "OBSERVED_L2_VWAP"
    assert report.observed_l2_execution_quotes > 0
    assert report.estimated_l2_market_impact_bps is not None
    assert report.estimated_l2_market_impact_bps > 0
    assert report.execution_cost_promotion_eligible is True


def test_replay_strict_l2_gate_fails_when_venue_has_only_top_of_book():
    from datetime import timedelta

    rows = candles("up", 180)
    quotes = []
    for candle in rows:
        mid = float(candle.close)
        bid, ask = mid * 0.9999, mid * 1.0001
        quotes.append({
            "timestamp": candle.timestamp - timedelta(seconds=30),
            "best_bid": bid, "best_ask": ask,
            "bid_size": 1_000_000.0, "ask_size": 1_000_000.0,
            "mid_price": (bid + ask) / 2,
            "spread_bps": (ask - bid) / ((ask + bid) / 2) * 10_000,
            "source": "bitget_linear",
        })
    report = run_agent_replay(
        rows, order_book_snapshots=quotes, order_book_l2_snapshots=[],
        execution_source="bitget_linear", require_observed_execution_costs=True,
        require_l2_execution_costs=True, execution_quote_max_age_seconds=60,
    )
    assert report.execution_cost_status == "INSUFFICIENT_DATA"
    assert report.l2_execution_cost_status == "INSUFFICIENT_L2_DATA"
    assert report.missing_l2_execution_quote_timestamps
    assert report.execution_cost_promotion_eligible is False
