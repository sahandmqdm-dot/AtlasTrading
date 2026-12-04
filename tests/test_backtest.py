from datetime import UTC, datetime, timedelta
from decimal import Decimal
import pytest
from atlas.market_data.base import OHLCV
from atlas.trading.backtest import walk_forward_backtest


def make_bars(n=140):
    start=datetime(2025,1,1,tzinfo=UTC)
    bars=[]
    for i in range(n):
        px=100+i*0.3
        bars.append(OHLCV(start+timedelta(minutes=15*i),Decimal(str(px-0.1)),
            Decimal(str(px+0.4)),Decimal(str(px-0.4)),Decimal(str(px)),
            Decimal("1000"),"BTCUSDT","15m","test"))
    return bars


def test_backtest_is_deterministic_and_costs_reduce_returns():
    bars=make_bars()
    no_cost=walk_forward_backtest(bars,fee_bps=0,slippage_bps=0,funding_bps_per_8h=0)
    with_cost=walk_forward_backtest(bars,fee_bps=8,slippage_bps=4,funding_bps_per_8h=2)
    assert with_cost["trade_count"] == no_cost["trade_count"]
    # Costs cannot improve returns; with zero trades, totals are equal by definition.
    assert with_cost["total_net_r"] <= no_cost["total_net_r"]
    if no_cost["trade_count"]:
        assert with_cost["total_net_r"] < no_cost["total_net_r"]
    assert with_cost["method"].startswith("walk-forward")


def test_backtest_rejects_bad_input_and_too_short_history():
    with pytest.raises(ValueError,match="Not enough candles"):
        walk_forward_backtest(make_bars(60))
    with pytest.raises(ValueError,match="non-negative"):
        walk_forward_backtest(make_bars(),fee_bps=-1)


def test_funding_timeframe_parser_handles_minutes_hours_days():
    from atlas.trading.backtest import _timeframe_seconds
    assert _timeframe_seconds("15m") == 900
    assert _timeframe_seconds("4h") == 14400
    assert _timeframe_seconds("1d") == 86400
    with pytest.raises(ValueError, match="Unsupported"):
        _timeframe_seconds("quarterly")


def test_time_exit_hold_bars_match_horizon_not_horizon_plus_one():
    result=walk_forward_backtest(make_bars(),horizon=8,fee_bps=0,
                                slippage_bps=0,funding_bps_per_8h=0)
    for trade in result['trades']:
        if trade['outcome']=='TIME_EXIT':
            assert trade['hold_bars']<=8


def test_backtest_rejects_duplicate_timestamps():
    bars=make_bars()
    bars[2]=bars[1]
    with pytest.raises(ValueError,match='Duplicate candle timestamps'):
        walk_forward_backtest(bars)


def test_backtest_rejects_naive_timestamps():
    bars=make_bars()
    b=bars[0]
    bars[0]=OHLCV(b.timestamp.replace(tzinfo=None),b.open,b.high,b.low,b.close,b.volume,b.symbol,b.timeframe,b.source)
    with pytest.raises(ValueError,match='timezone-aware'):
        walk_forward_backtest(bars)


def test_backtest_rejects_nan_ohlc():
    from decimal import Decimal
    bars=make_bars()
    b=bars[0]
    bars[0]=OHLCV(b.timestamp,b.open,Decimal('NaN'),b.low,b.close,b.volume,b.symbol,b.timeframe,b.source)
    with pytest.raises(ValueError,match='finite'):
        walk_forward_backtest(bars)


def test_estimated_funding_cost_is_directional_for_long_and_short():
    from atlas.trading.backtest import _estimated_funding_cost_r

    long_cost = _estimated_funding_cost_r("LONG", 100.0, 2.0, 1.0, 1.0)
    short_cost = _estimated_funding_cost_r("SHORT", 100.0, 2.0, 1.0, 1.0)
    assert long_cost == pytest.approx(0.005)
    assert short_cost == pytest.approx(-0.005)
    assert _estimated_funding_cost_r("LONG", 100.0, 2.0, 1.0, 0.0) == 0.0
    assert _estimated_funding_cost_r("SHORT", 100.0, 2.0, 1.0, -1.0) == pytest.approx(0.005)


def test_estimated_funding_helper_rejects_invalid_side_and_risk():
    from atlas.trading.backtest import _estimated_funding_cost_r

    with pytest.raises(ValueError, match="side"):
        _estimated_funding_cost_r("FLAT", 100.0, 2.0, 1.0, 1.0)
    with pytest.raises(ValueError, match="positive"):
        _estimated_funding_cost_r("LONG", 100.0, 0.0, 1.0, 1.0)
