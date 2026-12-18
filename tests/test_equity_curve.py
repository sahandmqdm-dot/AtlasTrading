from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.backtesting.engine import BacktestResult, EquityPoint, _equity_point, run_backtest
from atlas.market_data.base import OHLCV


def test_equity_point_tracks_peak_and_drawdown():
    point = _equity_point(datetime(2026, 1, 1, tzinfo=UTC), 90, -10, 0, 1, 0, 100)
    assert point.equity == 90
    assert point.peak_equity == 100
    assert point.drawdown_pct == pytest.approx(10.0)


def test_backtest_result_equity_curve_is_backward_compatible():
    result = BacktestResult((), 0, 0, 0, 0, 0, 0, 0, 0)
    assert result.equity_curve == ()


def test_run_backtest_emits_equity_curve_snapshots():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    candles = []
    for i in range(80):
        price = Decimal("100") + Decimal(i) * Decimal("0.3")
        candles.append(
            OHLCV(
                start + timedelta(hours=i),
                price,
                price + Decimal("0.2"),
                price - Decimal("0.2"),
                price,
                Decimal("10"),
                "BTCUSDT",
                "1h",
                "test",
            )
        )
    result = run_backtest(candles)
    assert len(result.equity_curve) > 0
    assert all(isinstance(point, EquityPoint) for point in result.equity_curve)
    assert all(point.equity > 0 and 0 <= point.drawdown_pct <= 100 for point in result.equity_curve)
    assert result.max_drawdown_pct >= max(point.drawdown_pct for point in result.equity_curve)
    assert result.equity_curve[-1].timestamp == candles[-1].timestamp.isoformat()
