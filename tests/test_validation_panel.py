from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas.market_data.base import OHLCV
from atlas.ui.validation_panel import validation_cache_key


def _candle(offset: int) -> OHLCV:
    return OHLCV(
        timestamp=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=offset),
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100"),
        volume=Decimal("10"),
        symbol="BTC-USDT-SWAP",
        timeframe="1m",
        source="okx",
    )


def test_validation_cache_key_is_stable_for_same_candle_snapshot():
    snapshot = [_candle(1), _candle(2)]
    assert validation_cache_key("BTCUSDT", "1m", snapshot) == validation_cache_key(
        "BTCUSDT", "1m", snapshot
    )


def test_validation_cache_key_changes_for_symbol_timeframe_or_candle_data():
    candles = [_candle(1), _candle(2)]
    baseline = validation_cache_key("BTCUSDT", "1m", candles)
    assert baseline != validation_cache_key("ETHUSDT", "1m", candles)
    assert baseline != validation_cache_key("BTCUSDT", "5m", candles)
    assert baseline != validation_cache_key("BTCUSDT", "1m", [_candle(1), _candle(3)])
    assert baseline != validation_cache_key(
        "BTCUSDT", "1m", candles, {candles[0].timestamp.isoformat(): 0.0001}
    )
