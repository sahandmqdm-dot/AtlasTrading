from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from atlas.analysis.data_integrity import validate_candles

@dataclass
class Candle:
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    symbol: str="BTC-USDT-SWAP"
    timeframe: str="5m"
    source: str="okx"

def make(ts):
    return Candle(ts,100,105,95,101,12)

def test_valid_ordered_rows_pass():
    now=datetime.now(timezone.utc)
    report=validate_candles([make(now-timedelta(minutes=2)),make(now-timedelta(minutes=1))],now=now)
    assert report.valid

def test_future_timestamp_fails():
    now=datetime.now(timezone.utc)
    assert not validate_candles([make(now+timedelta(minutes=1))],now=now).valid

def test_bad_ohlc_bounds_fail():
    now=datetime.now(timezone.utc)
    c=make(now); c.high=99
    assert not validate_candles([c],now=now).valid

def test_nan_fails():
    now=datetime.now(timezone.utc)
    c=make(now); c.close=float("nan")
    assert not validate_candles([c],now=now).valid

def test_duplicate_timestamps_fail():
    now=datetime.now(timezone.utc)
    assert not validate_candles([make(now),make(now)],now=now).valid

def test_mixed_symbols_fail():
    now=datetime.now(timezone.utc)
    c=make(now-timedelta(minutes=1)); d=make(now); d.symbol="ETH-USDT-SWAP"
    assert not validate_candles([c,d],now=now).valid


def test_gap_is_reported_as_warning_without_invalidating_series():
    now = datetime.now(timezone.utc)
    report = validate_candles([make(now - timedelta(minutes=10)), make(now)], now=now)
    assert report.valid
    assert any("gap detected" in warning for warning in report.warnings)


def test_unsupported_timeframe_gap_detection_warns():
    now = datetime.now(timezone.utc)
    row = make(now)
    row.timeframe = "custom"
    report = validate_candles([row], now=now)
    assert report.valid
    assert any("unsupported timeframe" in warning for warning in report.warnings)
