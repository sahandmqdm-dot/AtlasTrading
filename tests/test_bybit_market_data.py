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


def test_available_symbols_filters_active_usdt_spot_markets_and_paginates():
    provider = BybitMarketDataProvider("spot")
    pages = [
        {
            "retCode": 0,
            "result": {
                "list": [
                    {"symbol": "BTCUSDT", "quoteCoin": "USDT", "status": "Trading", "symbolType": ""},
                    {"symbol": "ETHUSDT", "quoteCoin": "USDT", "status": "Trading", "symbolType": ""},
                    {"symbol": "BTCUSDC", "quoteCoin": "USDC", "status": "Trading"},
                    {"symbol": "OLDUSDT", "quoteCoin": "USDT", "status": "PreLaunch"},
                ],
                "nextPageCursor": "page-2",
            },
        },
        {
            "retCode": 0,
            "result": {
                "list": [
                    {"symbol": "SOLUSDT", "quoteCoin": "USDT", "status": "Trading", "symbolType": ""},
                ],
                "nextPageCursor": "",
            },
        },
    ]
    with patch.object(provider, "_get_json", side_effect=pages) as mocked:
        assert provider.fetch_available_symbols() == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    assert mocked.call_count == 2
    assert mocked.call_args_list[1].args[1]["cursor"] == "page-2"


def test_available_symbols_filters_linear_settlement_coin():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "result": {
            "list": [
                {"symbol": "BTCUSDT", "quoteCoin": "USDT", "settleCoin": "USDT", "contractType": "LinearPerpetual", "status": "Trading", "symbolType": ""},
                {"symbol": "XAUUSDT", "quoteCoin": "USDT", "settleCoin": "USDT", "contractType": "LinearPerpetual", "status": "Trading", "symbolType": "commodity"},
                {"symbol": "QQQUSDT", "quoteCoin": "USDT", "settleCoin": "USDT", "contractType": "LinearPerpetual", "status": "Trading", "symbolType": "ETF"},
                {"symbol": "BTCUSDC", "quoteCoin": "USDC", "settleCoin": "USDC", "contractType": "LinearPerpetual", "status": "Trading"},
                {"symbol": "OLDUSDT", "quoteCoin": "USDT", "settleCoin": "USDT", "contractType": "LinearPerpetual", "status": "Settling"},
            ],
            "nextPageCursor": "",
        },
    }
    with patch.object(provider, "_get_json", return_value=payload):
        assert provider.fetch_available_symbols() == ["BTCUSDT"]


def test_linear_capability_is_explicit():
    capabilities = BybitMarketDataProvider("linear").capabilities()
    assert capabilities.futures_ohlcv is True
    assert capabilities.spot_ohlcv is False
    assert capabilities.funding_rate is True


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


def test_linear_mark_price_keeps_mark_last_and_index_distinct():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "time": 1735689600000,
        "result": {
            "list": [
                {
                    "symbol": "BTCUSDT",
                    "markPrice": "100.5",
                    "lastPrice": "101.0",
                    "indexPrice": "100.2",
                }
            ]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload) as mocked:
        prices = provider.fetch_mark_price("BTCUSDT")
    assert prices["mark_price"] == pytest.approx(100.5)
    assert prices["last_price"] == pytest.approx(101.0)
    assert prices["index_price"] == pytest.approx(100.2)
    assert prices["source"] == "bybit"
    assert mocked.call_args.args[0] == "/v5/market/tickers"


def test_spot_bybit_cannot_be_used_as_futures_mark_price():
    with pytest.raises(ValueError, match="linear futures"):
        BybitMarketDataProvider("spot").fetch_mark_price("BTCUSDT")


def test_bybit_mark_price_invalid_payload_fails_closed():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "time": 1735689600000,
        "result": {
            "list": [
                {
                    "symbol": "BTCUSDT",
                    "markPrice": "NaN",
                    "lastPrice": "100",
                    "indexPrice": "100",
                }
            ]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(BybitMarketDataError):
            provider.fetch_mark_price("BTCUSDT")


def test_bybit_linear_fetches_funding_history_as_utc_iso_keys():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "result": {
            "list": [
                {"fundingRate": "0.0001", "fundingRateTimestamp": "1735689600000"},
                {"fundingRate": "-0.0002", "fundingRateTimestamp": "1735718400000"},
            ]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload) as mocked:
        rates = provider.fetch_funding_rate_history("BTC/USDT", limit=2)
    assert rates == {
        "2025-01-01T00:00:00+00:00": 0.0001,
        "2025-01-01T08:00:00+00:00": -0.0002,
    }
    mocked.assert_called_once_with(
        "/v5/market/funding/history",
        {"category": "linear", "symbol": "BTCUSDT", "limit": "2"},
    )


def test_bybit_funding_history_rejects_spot_and_invalid_inputs():
    provider = BybitMarketDataProvider("spot")
    with pytest.raises(ValueError, match="linear futures"):
        provider.fetch_funding_rate_history("BTCUSDT")
    linear = BybitMarketDataProvider("linear")
    with pytest.raises(ValueError):
        linear.fetch_funding_rate_history("bad symbol")
    with pytest.raises(ValueError):
        linear.fetch_funding_rate_history("BTCUSDT", limit=201)


@pytest.mark.parametrize(
    "row",
    [
        {"fundingRate": "NaN", "fundingRateTimestamp": "1735689600000"},
        {"fundingRate": "0.0001", "fundingRateTimestamp": "0"},
        {"fundingRate": "not-a-rate", "fundingRateTimestamp": "1735689600000"},
    ],
)
def test_bybit_funding_history_rejects_invalid_settlement_rows(row):
    provider = BybitMarketDataProvider("linear")
    payload = {"retCode": 0, "result": {"list": [row]}}
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(BybitMarketDataError, match="Invalid Bybit funding data"):
            provider.fetch_funding_rate_history("BTCUSDT")


def test_bybit_funding_history_rejects_duplicate_settlement_timestamps():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "result": {
            "list": [
                {"fundingRate": "0.0001", "fundingRateTimestamp": "1735689600000"},
                {"fundingRate": "0.0002", "fundingRateTimestamp": "1735689600000"},
            ]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(BybitMarketDataError, match="duplicate"):
            provider.fetch_funding_rate_history("BTCUSDT")


def test_bybit_current_linear_derivatives_metrics_are_normalized_and_timestamped():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "time": 1735689600000,
        "result": {
            "list": [{"symbol": "BTCUSDT", "fundingRate": "0.00015", "openInterest": "25000"}]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload) as mocked:
        metrics = provider.fetch_current_derivatives_metrics("BTC/USDT")
    assert metrics["funding_rate"] == pytest.approx(0.00015)
    assert metrics["open_interest"] == pytest.approx(25000)
    assert metrics["timestamp"] == "2025-01-01T00:00:00+00:00"
    assert metrics["source"] == "bybit"
    mocked.assert_called_once_with(
        "/v5/market/tickers", {"category": "linear", "symbol": "BTCUSDT"}
    )


def test_bybit_current_derivatives_metrics_reject_spot():
    with pytest.raises(ValueError, match="linear futures"):
        BybitMarketDataProvider("spot").fetch_current_derivatives_metrics("BTCUSDT")


@pytest.mark.parametrize(
    "row",
    [
        {"symbol": "BTCUSDT", "fundingRate": "NaN", "openInterest": "10"},
        {"symbol": "BTCUSDT", "fundingRate": "0.001", "openInterest": "-1"},
        {"symbol": "ETHUSDT", "fundingRate": "0.001", "openInterest": "10"},
    ],
)
def test_bybit_current_derivatives_metrics_invalid_response_fails_closed(row):
    provider = BybitMarketDataProvider("linear")
    payload = {"retCode": 0, "time": 1735689600000, "result": {"list": [row]}}
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(BybitMarketDataError):
            provider.fetch_current_derivatives_metrics("BTCUSDT")


def test_bybit_linear_position_tiers_normalize_percentages_and_deduction():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "result": {
            "list": [
                {"id": 1, "symbol": "BTCUSDT", "riskLimitValue": "200000",
                 "maintenanceMargin": "0.005", "initialMargin": "0.01",
                 "maxLeverage": "100", "mmDeduction": ""},
                {"id": 2, "symbol": "BTCUSDT", "riskLimitValue": "1000000",
                 "maintenanceMargin": "0.01", "initialMargin": "0.02",
                 "maxLeverage": "50", "mmDeduction": "1000"},
            ]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload) as mocked:
        tiers = provider.fetch_position_tiers("BTC/USDT")
    assert tiers[0]["min_notional"] == 0
    assert tiers[0]["max_notional"] == 200000
    assert tiers[0]["maintenance_margin_rate"] == pytest.approx(0.005)
    assert tiers[0]["initial_margin_rate"] == pytest.approx(0.01)
    assert tiers[0]["maintenance_margin_deduction"] == 0
    assert tiers[1]["min_notional"] == 200000
    assert tiers[1]["maintenance_margin_deduction"] == 1000
    assert tiers[1]["max_leverage"] == 50
    mocked.assert_called_once_with(
        "/v5/market/risk-limit", {"category": "linear", "symbol": "BTCUSDT"}
    )


def test_bybit_position_tiers_reject_spot_and_invalid_symbol():
    provider = BybitMarketDataProvider("spot")
    with pytest.raises(ValueError, match="linear futures"):
        provider.fetch_position_tiers("BTCUSDT")
    linear = BybitMarketDataProvider("linear")
    with pytest.raises(ValueError):
        linear.fetch_position_tiers("BTC-USDT")


@pytest.mark.parametrize(
    "rows",
    [
        [{"id": 1, "symbol": "ETHUSDT", "riskLimitValue": "100",
          "maintenanceMargin": "0.005", "initialMargin": "0.01",
          "maxLeverage": "50", "mmDeduction": "0"}],
        [{"id": 1, "symbol": "BTCUSDT", "riskLimitValue": "100",
          "maintenanceMargin": "1.01", "initialMargin": "0.01",
          "maxLeverage": "50", "mmDeduction": "0"}],
        [{"id": 1, "symbol": "BTCUSDT", "riskLimitValue": "100",
          "maintenanceMargin": "0.005", "initialMargin": "0.01",
          "maxLeverage": "50", "mmDeduction": "-1"}],
        [
            {"id": 1, "symbol": "BTCUSDT", "riskLimitValue": "100",
             "maintenanceMargin": "0.005", "initialMargin": "0.01",
             "maxLeverage": "50", "mmDeduction": "0"},
            {"id": 1, "symbol": "BTCUSDT", "riskLimitValue": "200",
             "maintenanceMargin": "1", "initialMargin": "2",
             "maxLeverage": "25", "mmDeduction": "50"},
        ],
    ],
)
def test_bybit_position_tiers_reject_invalid_exchange_rows(rows):
    provider = BybitMarketDataProvider("linear")
    with patch.object(provider, "_get_json", return_value={
        "retCode": 0, "result": {"list": rows}
    }):
        with pytest.raises(BybitMarketDataError, match="Invalid Bybit position risk tiers"):
            provider.fetch_position_tiers("BTCUSDT")


def test_bybit_position_tiers_accept_one_x_max_tier_with_full_initial_margin():
    provider = BybitMarketDataProvider("linear")
    payload = {"retCode": 0, "result": {"list": [
        {"id": 35, "symbol": "BTCUSDT", "riskLimitValue": "1200000000",
         "maintenanceMargin": "0.6", "initialMargin": "1",
         "maxLeverage": "1", "mmDeduction": "242382510"}
    ]}}
    with patch.object(provider, "_get_json", return_value=payload):
        tiers = provider.fetch_position_tiers("BTCUSDT")
    assert tiers[0]["maintenance_margin_rate"] == pytest.approx(0.6)
    assert tiers[0]["initial_margin_rate"] == pytest.approx(1.0)
    assert tiers[0]["max_leverage"] == pytest.approx(1.0)


def test_linear_symbol_catalogue_excludes_delivery_contracts_and_unknown_types():
    provider = BybitMarketDataProvider("linear")
    payload = {"retCode": 0, "result": {"list": [
        {"symbol": "BTCUSDT", "quoteCoin": "USDT", "settleCoin": "USDT",
         "contractType": "LinearPerpetual", "status": "Trading", "symbolType": ""},
        {"symbol": "BTCUSDT-30JUN27", "quoteCoin": "USDT", "settleCoin": "USDT",
         "contractType": "LinearFutures", "status": "Trading", "symbolType": ""},
        {"symbol": "MISSINGTYPEUSDT", "quoteCoin": "USDT", "settleCoin": "USDT",
         "status": "Trading", "symbolType": ""},
    ], "nextPageCursor": ""}}
    with patch.object(provider, "_get_json", return_value=payload):
        assert provider.fetch_available_symbols() == ["BTCUSDT"]


def test_bybit_linear_order_book_snapshot_preserves_exchange_timestamp_and_spread():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "result": {
            "s": "BTCUSDT", "ts": "1735689600000",
            "b": [["100", "2"], ["99", "3"]],
            "a": [["101", "4"], ["102", "5"]],
        },
    }
    with patch.object(provider, "_get_json", return_value=payload) as mocked:
        row = provider.fetch_order_book_snapshot("BTCUSDT", limit=5)
    assert row["timestamp"] == datetime(2025, 1, 1, tzinfo=UTC)
    assert row["source"] == "bybit_linear"
    assert row["best_bid"] == 100
    assert row["best_ask"] == 101
    assert row["spread_bps"] == pytest.approx((1 / 100.5) * 10000)
    mocked.assert_called_once_with("/v5/market/orderbook", {"category": "linear", "symbol": "BTCUSDT", "limit": "5"})


def test_bybit_linear_order_book_rejects_crossed_book_and_spot_mode():
    provider = BybitMarketDataProvider("linear")
    payload = {"retCode": 0, "result": {"s": "BTCUSDT", "ts": "1735689600000",
        "b": [["101", "2"]], "a": [["100", "3"]]}}
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(BybitMarketDataError, match="crossed or locked"):
            provider.fetch_order_book_snapshot("BTCUSDT")
    with pytest.raises(ValueError, match="linear futures"):
        BybitMarketDataProvider("spot").fetch_order_book_snapshot("BTCUSDT")
