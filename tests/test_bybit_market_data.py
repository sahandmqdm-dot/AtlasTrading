from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from atlas.market_data.bybit import BybitMarketDataError, BybitMarketDataProvider


def _response(payload: dict) -> MagicMock:
    response = MagicMock()
    response.__enter__.return_value.read.return_value = __import__("json").dumps(payload).encode()
    return response


def test_spot_kline_is_normalized_and_sorted():
    payload = {
        "retCode": 0,
        "result": {
            "list": [
                ["1735689660000", "101", "103", "100", "102", "12", "1200"],
                ["1735689600000", "99", "102", "98", "101", "10", "1000"],
            ]
        },
    }
    provider = BybitMarketDataProvider("spot")
    with patch("atlas.market_data.bybit.urlopen", return_value=_response(payload)) as mocked:
        candles = provider.fetch_ohlcv("BTC/USDT", "1m", 2)

    assert len(candles) == 2
    assert candles[0].timestamp == datetime(2025, 1, 1, tzinfo=UTC)
    assert candles[0].source == "bybit"
    assert candles[0].symbol == "BTCUSDT"
    assert candles[0].close == 101
    assert "category=spot" in mocked.call_args.args[0].full_url


def test_linear_capability_is_explicit():
    capabilities = BybitMarketDataProvider("linear").capabilities()
    assert capabilities.futures_ohlcv is True
    assert capabilities.spot_ohlcv is False
    assert capabilities.funding_rate is False


@pytest.mark.parametrize("symbol", ["", "BTC-USDT", "BTC USDT", "A"])
def test_invalid_symbols_are_rejected(symbol):
    provider = BybitMarketDataProvider()
    with pytest.raises(ValueError):
        provider.fetch_ohlcv(symbol, "1m")


def test_unsupported_timeframe_and_limit_are_rejected():
    provider = BybitMarketDataProvider()
    with pytest.raises(ValueError):
        provider.fetch_ohlcv("BTCUSDT", "2m")
    with pytest.raises(ValueError):
        provider.fetch_ohlcv("BTCUSDT", "1m", 1001)


def test_api_error_fails_closed():
    provider = BybitMarketDataProvider()
    with patch(
        "atlas.market_data.bybit.urlopen",
        return_value=_response({"retCode": 10001, "retMsg": "invalid symbol"}),
    ):
        with pytest.raises(BybitMarketDataError):
            provider.fetch_ohlcv("BTCUSDT", "1m")


def test_health_reports_unavailable_on_transport_error():
    provider = BybitMarketDataProvider()
    with patch("atlas.market_data.bybit.urlopen", side_effect=OSError("offline")):
        assert provider.health()["status"] == "unavailable"
