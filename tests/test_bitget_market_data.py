from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from atlas.market_data.bitget import BitgetMarketDataError, BitgetMarketDataProvider


def test_active_usdt_perpetual_contract_filtering():
    provider = BitgetMarketDataProvider()
    payload = {"code": "00000", "data": [
        {"symbol": "BTCUSDT", "quoteCoin": "USDT", "symbolType": "perpetual", "symbolStatus": "normal", "isRwa": "NO"},
        {"symbol": "ETHUSDT", "quoteCoin": "USDT", "symbolType": "perpetual", "symbolStatus": "normal", "isRwa": "NO"},
        {"symbol": "NVDAUSDT", "quoteCoin": "USDT", "symbolType": "perpetual", "symbolStatus": "normal", "isRwa": "YES"},
        {"symbol": "XAUUSDT", "quoteCoin": "USDT", "symbolType": "perpetual", "symbolStatus": "normal", "isRwa": "YES"},
        {"symbol": "BTCUSDC", "quoteCoin": "USDC", "symbolType": "perpetual", "symbolStatus": "normal"},
        {"symbol": "OLDUSDT", "quoteCoin": "USDT", "symbolType": "perpetual", "symbolStatus": "offline"},
        {"symbol": "DATEDUSDT", "quoteCoin": "USDT", "symbolType": "delivery", "symbolStatus": "normal"},
    ]}
    with patch.object(provider, "_get_json", return_value=payload):
        assert provider.fetch_available_symbols() == ["BTCUSDT", "ETHUSDT"]


def test_bitget_candles_are_sorted_and_normalized():
    provider = BitgetMarketDataProvider()
    payload = {"code": "00000", "data": [
        ["1735689660000", "101", "103", "100", "102", "12", "1100"],
        ["1735689600000", "99", "102", "98", "101", "10", "900"],
    ]}
    with patch.object(provider, "_get_json", return_value=payload):
        rows = provider.fetch_ohlcv("BTCUSDT", "1m", 2)
    assert len(rows) == 2
    assert rows[0].timestamp == datetime(2025, 1, 1, tzinfo=UTC)
    assert rows[0].source == "bitget"
    assert rows[-1].close == 102


def test_bitget_rejects_invalid_candle_range():
    provider = BitgetMarketDataProvider()
    payload = {"code": "00000", "data": [
        ["1735689660000", "101", "99", "100", "102", "12", "1100"]
    ]}
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(BitgetMarketDataError, match="Invalid Bitget candle"):
            provider.fetch_ohlcv("BTCUSDT", "1m", 1)


def test_bitget_ticker_derivatives_metrics():
    provider = BitgetMarketDataProvider()
    row = {
        "symbol": "BTCUSDT", "fundingRate": "0.0001", "holdingAmount": "100",
        "usdtVolume": "2500000", "change24h": "0.025", "ts": "1735689600000",
    }
    with patch.object(provider, "fetch_ticker", return_value=row):
        result = provider.fetch_current_derivatives_metrics("BTCUSDT")
    assert result["funding_rate"] == pytest.approx(0.0001)
    assert result["open_interest"] == pytest.approx(100)
    assert result["turnover_24h"] == pytest.approx(2_500_000)
    assert result["price_change_24h_pct"] == pytest.approx(2.5)


@pytest.mark.parametrize("symbol", ["", "BTCUSD", "BTC/ETH", "BTCUSDC"])
def test_bitget_rejects_non_usdt_perpetual_symbols(symbol):
    with pytest.raises(ValueError):
        BitgetMarketDataProvider().fetch_ohlcv(symbol, "15m")


def test_bitget_candle_end_time_is_forwarded_to_exchange():
    provider = BitgetMarketDataProvider()
    payload = {"code": "00000", "data": [
        ["1735689660000", "101", "103", "100", "102", "12", "1100"],
    ]}
    with patch.object(provider, "_get_json", return_value=payload) as request:
        provider.fetch_ohlcv("BTCUSDT", "1m", 1, end_time_ms=1735689720000)
    assert request.call_args.args[1]["endTime"] == "1735689720000"


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "123"])
def test_bitget_rejects_invalid_end_time(value):
    with pytest.raises(ValueError, match="end_time_ms"):
        BitgetMarketDataProvider().fetch_ohlcv("BTCUSDT", "1m", 1, end_time_ms=value)


def test_bitget_historical_candles_use_history_endpoint():
    provider = BitgetMarketDataProvider()
    payload = {"code": "00000", "data": [
        ["1735689660000", "101", "103", "100", "102", "12", "1100"],
    ]}
    with patch.object(provider, "_get_json", return_value=payload) as request:
        provider.fetch_ohlcv("BTCUSDT", "15m", 1, end_time_ms=1735689720000, historical=True)
    assert request.call_args.args[0] == "/api/v2/mix/market/history-candles"
    assert request.call_args.args[1]["endTime"] == "1735689720000"


def test_bitget_historical_limit_cannot_exceed_200():
    with pytest.raises(ValueError, match="1 and 200"):
        BitgetMarketDataProvider().fetch_ohlcv("BTCUSDT", "15m", 201, historical=True)


def test_bitget_funding_history_parses_realized_settlements():
    provider = BitgetMarketDataProvider()
    payload = {"code": "00000", "data": [
        {"symbol": "BTCUSDT", "fundingRate": "-0.0002", "fundingTime": "1735718400000"},
        {"symbol": "BTCUSDT", "fundingRate": "0.0001", "fundingTime": "1735689600000"},
    ]}
    with patch.object(provider, "_get_json", return_value=payload) as request:
        rows = provider.fetch_funding_rate_history("BTCUSDT", page_size=100, page_no=2)
    assert request.call_args.args[0] == "/api/v2/mix/market/history-fund-rate"
    assert request.call_args.args[1] == {
        "symbol": "BTCUSDT", "productType": "USDT-FUTURES", "pageSize": "100", "pageNo": "2"
    }
    assert rows[0]["funding_rate"] == pytest.approx(0.0001)
    assert rows[0]["timestamp"] == datetime(2025, 1, 1, tzinfo=UTC)
    assert rows[1]["funding_rate"] == pytest.approx(-0.0002)


@pytest.mark.parametrize("page_size,page_no", [(0, 1), (101, 1), (10, 0), (10, True)])
def test_bitget_funding_history_rejects_invalid_pagination(page_size, page_no):
    with pytest.raises(ValueError):
        BitgetMarketDataProvider().fetch_funding_rate_history(
            "BTCUSDT", page_size=page_size, page_no=page_no
        )


def test_bitget_funding_history_rejects_nan_and_duplicate_settlements():
    provider = BitgetMarketDataProvider()
    bad = {"code": "00000", "data": [
        {"symbol": "BTCUSDT", "fundingRate": "NaN", "fundingTime": "1735689600000"}
    ]}
    with patch.object(provider, "_get_json", return_value=bad):
        with pytest.raises(BitgetMarketDataError, match="Invalid Bitget funding"):
            provider.fetch_funding_rate_history("BTCUSDT")
    duplicate = {"code": "00000", "data": [
        {"symbol": "BTCUSDT", "fundingRate": "0.1", "fundingTime": "1735689600000"},
        {"symbol": "BTCUSDT", "fundingRate": "0.2", "fundingTime": "1735689600000"},
    ]}
    with patch.object(provider, "_get_json", return_value=duplicate):
        with pytest.raises(BitgetMarketDataError, match="Invalid Bitget funding"):
            provider.fetch_funding_rate_history("BTCUSDT")


def test_bitget_order_book_snapshot_derives_spread_and_exchange_timestamp():
    provider = BitgetMarketDataProvider()
    payload = {"code": "00000", "data": {
        "ts": "1735689600000", "b": [["99", "2"]], "a": [["101", "3"]]
    }}
    with patch.object(provider, "_get_json", return_value=payload):
        row = provider.fetch_order_book_snapshot("BTCUSDT", limit=5)
    assert row["timestamp"] == datetime(2025, 1, 1, tzinfo=UTC)
    assert row["mid_price"] == pytest.approx(100)
    assert row["spread_bps"] == pytest.approx(200)
    assert row["bid_size"] == pytest.approx(2)


def test_bitget_order_book_snapshot_rejects_crossed_book():
    provider = BitgetMarketDataProvider()
    payload = {"code": "00000", "data": {
        "ts": "1735689600000", "b": [["101", "2"]], "a": [["100", "3"]]
    }}
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(BitgetMarketDataError, match="Invalid Bitget order-book"):
            provider.fetch_order_book_snapshot("BTCUSDT", limit=5)


def test_bitget_public_position_tiers_are_normalized_and_source_tagged():
    provider = BitgetMarketDataProvider()
    payload = {"code": "00000", "data": [
        {"symbol": "BTCUSDT", "level": "1", "startUnit": "0", "endUnit": "50000",
         "leverage": "125", "keepMarginRate": "0.004"},
        {"symbol": "BTCUSDT", "level": "2", "startUnit": "50000", "endUnit": "200000",
         "leverage": "100", "keepMarginRate": "0.005"},
    ]}
    with patch.object(provider, "_get_json", return_value=payload) as request:
        tiers = provider.fetch_position_tiers("BTC/USDT")
    assert request.call_args.args[0] == "/api/v2/mix/market/query-position-lever"
    assert request.call_args.args[1] == {"productType": "USDT-FUTURES", "symbol": "BTCUSDT"}
    assert tiers[0]["min_notional"] == 0
    assert tiers[0]["max_notional"] == 50000
    assert tiers[0]["maintenance_margin_rate"] == pytest.approx(0.004)
    assert tiers[0]["max_leverage"] == 125
    assert tiers[0]["maintenance_margin_deduction"] == 0
    assert tiers[0]["maintenance_margin_deduction_verified"] is False
    assert tiers[0]["source"] == "bitget_public_position_tier"


@pytest.mark.parametrize("rows", [
    [{"symbol": "ETHUSDT", "level": "1", "startUnit": "0", "endUnit": "50000",
      "leverage": "100", "keepMarginRate": "0.004"}],
    [{"symbol": "BTCUSDT", "level": "1", "startUnit": "0", "endUnit": "50000",
      "leverage": "100", "keepMarginRate": "1.1"}],
    [{"symbol": "BTCUSDT", "level": "1", "startUnit": "0", "endUnit": "50000",
      "leverage": "0", "keepMarginRate": "0.004"}],
    [{"symbol": "BTCUSDT", "level": "1", "startUnit": "0", "endUnit": "50000",
      "leverage": "100", "keepMarginRate": "0.004"},
     {"symbol": "BTCUSDT", "level": "2", "startUnit": "40000", "endUnit": "90000",
      "leverage": "50", "keepMarginRate": "0.01"}],
])
def test_bitget_position_tiers_reject_symbol_rate_or_gap_errors(rows):
    provider = BitgetMarketDataProvider()
    with patch.object(provider, "_get_json", return_value={"code": "00000", "data": rows}):
        with pytest.raises(BitgetMarketDataError, match="Invalid Bitget position tier"):
            provider.fetch_position_tiers("BTCUSDT")
