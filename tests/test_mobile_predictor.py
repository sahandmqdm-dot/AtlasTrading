from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV
from atlas.trading.mobile_predictor import predict_ohlcv


def candles(trend):
    base = datetime(2026, 1, 1, tzinfo=UTC)
    out = []
    for i in range(120):
        if trend == 'up':
            price = 100 + i * 0.25
        elif trend == 'down':
            price = 160 - i * 0.25
        else:
            price = 100 + (0.01 if i % 2 else -0.01)
        out.append(OHLCV(
            base + timedelta(minutes=15*i), Decimal(str(price-0.1)),
            Decimal(str(price+0.3)), Decimal(str(price-0.3)),
            Decimal(str(price)), Decimal('1000'), 'BTCUSDT', '15m', 'mock'))
    return out


def test_predictor_rejects_overextended_linear_trends_and_flat_market():
    # Synthetic monotonic trends are deliberately late-entry examples, not realistic setups.
    up = predict_ohlcv(candles('up'))
    down = predict_ohlcv(candles('down'))
    flat = predict_ohlcv(candles('flat'))
    assert up['direction'] == 'WAIT' and up['late_entry']
    assert down['direction'] == 'WAIT' and down['late_entry']
    assert flat['direction'] == 'WAIT'


def test_predictor_rejects_insufficient_and_bad_candles():
    with pytest.raises(ValueError, match='60 candles'):
        predict_ohlcv(candles('up')[:59])
    bad = candles('up')
    bad[-1] = OHLCV(bad[-1].timestamp, bad[-1].open, Decimal('1'), bad[-1].low, bad[-1].close, bad[-1].volume, bad[-1].symbol, bad[-1].timeframe, bad[-1].source)
    with pytest.raises(ValueError, match='Inconsistent candle OHLC'):
        predict_ohlcv(bad)


from atlas.trading.mobile_predictor import confirm_multi_timeframe


def test_mtf_confirms_all_three_directions():
    results={tf:{'direction':'LONG'} for tf in ('15m','1h','4h')}
    gate=confirm_multi_timeframe(results)
    assert gate['status']=='CONFIRMED'
    assert gate['direction']=='LONG'
    assert gate['confirmed'] is True


def test_mtf_conflict_fails_closed():
    results={'15m':{'direction':'LONG'},'1h':{'direction':'SHORT'},'4h':{'direction':'LONG'}}
    gate=confirm_multi_timeframe(results)
    assert gate['status']=='CONFLICT'
    assert gate['direction']=='WAIT'
    assert not gate['confirmed']


def test_mtf_missing_timeframe_is_blocked():
    gate=confirm_multi_timeframe({'15m':{'direction':'LONG'},'1h':{'direction':'LONG'}})
    assert gate['status']=='BLOCKED'
    assert gate['missing_timeframes']==['4h']


def test_mtf_neutral_entry_is_no_entry():
    results={tf:{'direction':'WAIT'} for tf in ('15m','1h','4h')}
    gate=confirm_multi_timeframe(results)
    assert gate['status']=='NO_ENTRY'
    assert gate['direction']=='WAIT'
