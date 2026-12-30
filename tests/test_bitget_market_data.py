from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from atlas.market_data.bitget import BitgetMarketDataError, BitgetMarketDataProvider


def test_active_usdt_perpetual_contract_filtering():
    provider = BitgetMarketDataProvider()
    payload = {
        "code": "00000",
        "data": [
            {
                "symbol": "BTCUSDT",
                "quoteCoin": "USDT",
                "symbolType": "perpetual",
                "symbolStatus": "normal",
                "isRwa": "NO",
            },
            {
                "symbol": "ETHUSDT",
                "quoteCoin": "USDT",
                "symbolType": "perpetual",
                "symbolStatus": "normal",
                "isRwa": "NO",
            },
            {
                "symbol": "NVDAUSDT",
                "quoteCoin": "USDT",
                "symbolType": "perpetual",
                "symbolStatus": "normal",
                "isRwa": "YES",
            },
            {
                "symbol": "XAUUSDT",
                "quoteCoin": "USDT",
                "symbolType": "perpetual",
                "symbolStatus": "normal",
                "isRwa": "YES",
            },
            {
                "symbol": "BTCUSDC",
                "quoteCoin": "USDC",
                "symbolType": "perpetual",
                "symbolStatus": "normal",
            },
            {
                "symbol": "OLDUSDT",
                "quoteCoin": "USDT",
                "symbolType": "perpetual",
                "symbolStatus": "offline",
            },
            {
                "symbol": "DATEDUSDT",
                "quoteCoin": "USDT",
                "symbolType": "delivery",
                "symbolStatus": "normal",
            },
        ],
    }
    with patch.object(provider, "_get_json", return_value=payload):
        assert provider.fetch_available_symbols() == ["BTCUSDT", "ETHUSDT"]


def test_bitget_candles_are_sorted_and_normalized():
    provider = BitgetMarketDataProvider()
    payload = {
        "code": "00000",
        "data": [
            ["1735689660000", "101", "103", "100", "102", "12", "1100"],
            ["1735689600000", "99", "102", "98", "101", "10", "900"],
        ],
    }
    with patch.object(provider, "_get_json", return_value=payload):
        rows = provider.fetch_ohlcv("BTCUSDT", "1m", 2)
    assert len(rows) == 2
    assert rows[0].timestamp == datetime(2025, 1, 1, tzinfo=UTC)
    assert rows[0].source == "bitget"
    assert rows[-1].close == 102


def test_bitget_orderbook_preserves_optional_exchange_timestamp_and_lineage():
    provider = BitgetMarketDataProvider()
    payload = {
        "code": "00000",
        "data": {
            "ts": "1764000000000",
            "bids": [["99", "2"]],
            "asks": [["101", "3"]],
        },
    }
    with patch.object(provider, "_get_json", return_value=payload):
        book = provider.fetch_order_book("BTCUSDT")
    assert book["observed_at"] == datetime.fromtimestamp(1764000000, tz=UTC).isoformat()
    assert book["timestamp_precision"] == "ms"
    assert book["timestamp_semantics"] == "ORDER_BOOK_SNAPSHOT_TIME"
    assert book["source_timestamp_available"] is True
    assert len(book["raw_payload_hash"]) == 64
    assert book["received_at"] is not None
    assert book["processed_at"] is not None


def test_bitget_orderbook_without_exchange_timestamp_is_not_pit_eligible():
    provider = BitgetMarketDataProvider()
    payload = {
        "code": "00000",
        "data": {"bids": [["99", "2"]], "asks": [["101", "3"]]},
    }
    with patch.object(provider, "_get_json", return_value=payload):
        book = provider.fetch_order_book("BTCUSDT")
    assert book["observed_at"] is None
    assert book["received_at"] is not None
    assert book["source_timestamp_available"] is False


def test_bitget_orderbook_rejects_malformed_exchange_timestamp():
    provider = BitgetMarketDataProvider()
    payload = {
        "code": "00000",
        "data": {"ts": "not-a-timestamp", "bids": [["99", "2"]], "asks": [["101", "3"]]},
    }
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(BitgetMarketDataError, match="invalid ts"):
            provider.fetch_order_book("BTCUSDT")


def test_bitget_rejects_invalid_candle_range():
    provider = BitgetMarketDataProvider()
    payload = {
        "code": "00000",
        "data": [["1735689660000", "101", "99", "100", "102", "12", "1100"]],
    }
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(BitgetMarketDataError, match="Invalid Bitget candle"):
            provider.fetch_ohlcv("BTCUSDT", "1m", 1)


def test_bitget_ticker_derivatives_metrics():
    provider = BitgetMarketDataProvider()
    row = {
        "symbol": "BTCUSDT",
        "fundingRate": "0.0001",
        "holdingAmount": "100",
        "usdtVolume": "2500000",
        "change24h": "0.025",
        "ts": "1735689600000",
    }
    with patch.object(provider, "fetch_ticker", return_value=row):
        result = provider.fetch_current_derivatives_metrics("BTCUSDT")
    assert result["funding_rate"] == pytest.approx(0.0001)
    assert result["open_interest"] == pytest.approx(100)
    assert result["open_interest_unit"] == "BASE_ASSET"
    assert result["turnover_24h"] == pytest.approx(2_500_000)
    assert result["price_change_24h_pct"] == pytest.approx(2.5)


@pytest.mark.parametrize("symbol", ["", "BTCUSD", "BTC/ETH", "BTCUSDC"])
def test_bitget_rejects_non_usdt_perpetual_symbols(symbol):
    with pytest.raises(ValueError):
        BitgetMarketDataProvider().fetch_ohlcv(symbol, "15m")
