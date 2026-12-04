from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from atlas.market_data.okx import OKXMarketDataError, OKXMarketDataProvider


def _response(payload: dict) -> MagicMock:
    response = MagicMock()
    response.__enter__.return_value.read.return_value = __import__("json").dumps(payload).encode()
    return response


def test_okx_api_base_url_can_be_overridden_by_environment(monkeypatch):
    monkeypatch.setenv("OKX_API_BASE_URL", "https://eea.okx.com/")
    provider = OKXMarketDataProvider()
    assert provider.base_url == "https://eea.okx.com"


def test_linear_swap_candles_are_sorted_and_unconfirmed_rows_ignored():
    payload = {
        "code": "0",
        "data": [
            ["1735689660000", "101", "103", "100", "102", "12", "11", "1100", "1"],
            ["1735689600000", "99", "102", "98", "101", "10", "9", "900", "1"],
            ["1735689720000", "102", "104", "101", "103", "8", "7", "700", "0"],
        ],
    }
    provider = OKXMarketDataProvider()
    with patch("atlas.market_data.okx.urlopen", return_value=_response(payload)) as mocked:
        candles = provider.fetch_ohlcv("BTCUSDT", "1m", 3)

    assert len(candles) == 2
    assert candles[0].timestamp == datetime(2025, 1, 1, tzinfo=UTC)
    assert candles[-1].source == "okx"
    assert candles[-1].symbol == "BTC-USDT-SWAP"
    assert "instId=BTC-USDT-SWAP" in mocked.call_args.args[0].full_url


def test_transport_errors_include_endpoint_path_for_diagnosis():
    provider = OKXMarketDataProvider()
    from urllib.error import URLError

    with patch("atlas.market_data.okx.urlopen", side_effect=URLError("handshake timeout")):
        with pytest.raises(OKXMarketDataError, match="/api/v5/market/candles"):
            provider.fetch_ohlcv("BTCUSDT", "15m", limit=1)


def test_available_symbols_include_only_live_usdt_linear_swaps():
    provider = OKXMarketDataProvider()
    payload = {
        "code": "0",
        "data": [
            {"instId": "BTC-USDT-SWAP", "settleCcy": "USDT", "state": "live"},
            {"instId": "ETH-USDT-SWAP", "settleCcy": "USDT", "state": "live"},
            {"instId": "BTC-USD-SWAP", "settleCcy": "BTC", "state": "live"},
            {"instId": "OLD-USDT-SWAP", "settleCcy": "USDT", "state": "suspend"},
            {"instId": "BTC-USDT", "settleCcy": "USDT", "state": "live"},
        ],
    }
    with patch.object(provider, "_get_json", return_value=payload):
        assert provider.fetch_available_symbols() == ["BTCUSDT", "ETHUSDT"]


def test_okx_capability_is_explicitly_linear_futures():
    capabilities = OKXMarketDataProvider().capabilities()
    assert capabilities.futures_ohlcv is True
    assert capabilities.spot_ohlcv is False
    assert capabilities.funding_rate is True
    assert capabilities.open_interest is True
    assert capabilities.liquidations is True
    assert capabilities.order_book is True


@pytest.mark.parametrize("symbol", ["", "BTC-USD", "BTC/ETH", "BTCUSDC"])
def test_unsupported_instruments_are_rejected(symbol):
    with pytest.raises(ValueError):
        OKXMarketDataProvider().fetch_ohlcv(symbol, "15m")


def test_api_error_fails_closed():
    provider = OKXMarketDataProvider()
    with patch(
        "atlas.market_data.okx.urlopen",
        return_value=_response({"code": "51000", "msg": "invalid instrument", "data": []}),
    ):
        with pytest.raises(OKXMarketDataError):
            provider.fetch_ohlcv("BTCUSDT", "15m")


def test_derivatives_metrics_normalize_funding_depth_and_liquidations():
    provider = OKXMarketDataProvider()
    payloads = {
        "/api/v5/public/funding-rate": {"data": [{"fundingRate": "0.0001", "ts": "1735689600000"}]},
        "/api/v5/public/open-interest": {"data": [{"oiCcy": "100.5", "oi": "10050", "ts": "1735689600000"}]},
        "/api/v5/market/books": {
            "data": [{"bids": [["100", "10"]], "asks": [["101", "4.95049504950495"]]}],
        },
        "/api/v5/public/liquidation-orders": {
            "data": [
                {
                    "details": [
                        {"posSide": "long", "sz": "5"},
                        {"posSide": "short", "sz": "15"},
                    ]
                }
            ]
        },
    }
    with patch.object(provider, "_get_json", side_effect=lambda path, _params: payloads[path]):
        metrics = provider.fetch_derivatives_metrics("BTCUSDT")

    assert metrics["funding_rate"] == pytest.approx(0.0001)
    assert metrics["open_interest"] == pytest.approx(100.5)
    assert metrics["order_flow_imbalance"] == pytest.approx((1000 - 500) / (1000 + 500), abs=1e-6)
    assert metrics["liquidation_imbalance"] == pytest.approx(0.5)
    assert metrics["liquidation_count"] == 2


def test_historical_open_interest_array_rows_and_change_are_normalized():
    provider = OKXMarketDataProvider()
    payload = {
        "code": "0",
        "data": [
            ["3000", "110", "11.0", "1100"],
            ["2000", "100", "10.0", "1000"],
        ],
    }
    with patch.object(provider, "_get_json", return_value=payload) as mocked:
        result = provider.fetch_open_interest_change("BTCUSDT", period="1H", limit=2)
    assert result["open_interest_change_pct"] == pytest.approx(10.0)
    assert result["open_interest_observations"] == 2
    assert mocked.call_args.args[0] == "/api/v5/rubik/stat/contracts/open-interest-history"


def test_realized_funding_history_maps_settlement_times_to_utc():
    provider = OKXMarketDataProvider()
    payload = {
        "code": "0",
        "data": [
            {"fundingTime": "1735689600000", "realizedRate": "0.0002"},
            {"fundingTime": "1735718400000", "fundingRate": "-0.0001"},
        ],
    }
    with patch.object(provider, "_get_json", return_value=payload):
        result = provider.fetch_funding_rate_history("BTCUSDT", limit=2)
    assert result["2025-01-01T00:00:00+00:00"] == pytest.approx(0.0002)
    assert result["2025-01-01T08:00:00+00:00"] == pytest.approx(-0.0001)


def test_position_tiers_and_contract_value_are_exchange_sourced():
    provider = OKXMarketDataProvider()
    tiers = {
        "code": "0",
        "data": [
            {
                "tier": "1",
                "minSz": "0",
                "maxSz": "1000",
                "mmr": "0.004",
                "imr": "0.01",
                "maxLever": "100",
                "instFamily": "BTC-USDT",
            }
        ],
    }
    instrument = {"code": "0", "data": [{"ctVal": "0.01"}]}
    with patch.object(provider, "_get_json", side_effect=[tiers, instrument]):
        parsed = provider.fetch_position_tiers("BTCUSDT")
        contract_value = provider.fetch_contract_value("BTCUSDT")
    assert parsed[0]["maintenance_margin_rate"] == pytest.approx(0.004)
    assert parsed[0]["tier"] == 1
    assert contract_value == pytest.approx(0.01)


def test_okx_mark_price_uses_authoritative_mark_ticker_and_index_endpoints():
    provider = OKXMarketDataProvider()
    payloads = {
        "/api/v5/public/mark-price": {
            "code": "0",
            "data": [{"instId": "BTC-USDT-SWAP", "markPx": "100.5", "ts": "1735689600000"}],
        },
        "/api/v5/market/ticker": {
            "code": "0",
            "data": [{"instId": "BTC-USDT-SWAP", "last": "101.0", "ts": "1735689600000"}],
        },
        "/api/v5/market/index-tickers": {
            "code": "0",
            "data": [{"instId": "BTC-USDT", "idxPx": "100.2", "ts": "1735689600000"}],
        },
    }
    with patch.object(
        provider, "_get_json", side_effect=lambda path, params: payloads[path]
    ) as mocked:
        prices = provider.fetch_mark_price("BTCUSDT")
    assert prices["mark_price"] == pytest.approx(100.5)
    assert prices["last_price"] == pytest.approx(101.0)
    assert prices["index_price"] == pytest.approx(100.2)
    assert prices["source"] == "okx"
    assert mocked.call_count == 3


def test_okx_mark_price_rejects_missing_or_invalid_exchange_price():
    provider = OKXMarketDataProvider()
    payloads = {
        "/api/v5/public/mark-price": {
            "code": "0",
            "data": [{"instId": "BTC-USDT-SWAP", "markPx": "", "ts": "1735689600000"}],
        },
        "/api/v5/market/ticker": {
            "code": "0",
            "data": [{"instId": "BTC-USDT-SWAP", "last": "101.0"}],
        },
        "/api/v5/market/index-tickers": {
            "code": "0",
            "data": [{"instId": "BTC-USDT", "idxPx": "100.2"}],
        },
    }
    with patch.object(provider, "_get_json", side_effect=lambda path, params: payloads[path]):
        with pytest.raises(OKXMarketDataError):
            provider.fetch_mark_price("BTCUSDT")


def test_okx_funding_history_rejects_duplicate_settlement_timestamps():
    provider = OKXMarketDataProvider()
    payload = {
        "code": "0",
        "data": [
            {"fundingTime": "1735689600000", "realizedRate": "0.0002"},
            {"fundingTime": "1735689600000", "realizedRate": "0.0003"},
        ],
    }
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(OKXMarketDataError, match="duplicate funding history timestamp"):
            provider.fetch_funding_rate_history("BTCUSDT", limit=2)


def test_okx_derivatives_metrics_rejects_crossed_order_book():
    provider = OKXMarketDataProvider()
    payloads = {
        "/api/v5/public/funding-rate": {"data": [{"fundingRate": "0.0001", "ts": "1735689600000"}]},
        "/api/v5/public/open-interest": {"data": [{"oiCcy": "100.5", "oi": "10050", "ts": "1735689600000"}]},
        "/api/v5/market/books": {"data": [{"bids": [["100", "10"]], "asks": [["99", "5"]]}]},
        "/api/v5/public/liquidation-orders": {"data": []},
    }
    with patch.object(provider, "_get_json", side_effect=lambda path, _params: payloads[path]):
        with pytest.raises(OKXMarketDataError, match="crossed or locked"):
            provider.fetch_derivatives_metrics("BTCUSDT")


def test_okx_derivatives_metrics_rejects_nonfinite_depth():
    provider = OKXMarketDataProvider()
    payloads = {
        "/api/v5/public/funding-rate": {"data": [{"fundingRate": "0.0001", "ts": "1735689600000"}]},
        "/api/v5/public/open-interest": {"data": [{"oiCcy": "100.5", "oi": "10050", "ts": "1735689600000"}]},
        "/api/v5/market/books": {"data": [{"bids": [["NaN", "10"]], "asks": [["101", "5"]]}]},
        "/api/v5/public/liquidation-orders": {"data": []},
    }
    with patch.object(provider, "_get_json", side_effect=lambda path, _params: payloads[path]):
        with pytest.raises(OKXMarketDataError, match="invalid order-book price or size"):
            provider.fetch_derivatives_metrics("BTCUSDT")


def test_okx_historical_open_interest_rejects_duplicate_timestamps():
    provider = OKXMarketDataProvider()
    payload = {
        "code": "0",
        "data": [
            ["3000", "110", "11.0", "1100"],
            ["3000", "111", "11.1", "1110"],
        ],
    }
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(
            OKXMarketDataError, match="duplicate historical open-interest timestamp"
        ):
            provider.fetch_historical_open_interest("BTCUSDT", period="1H", limit=2)


def test_okx_derivatives_metrics_rejects_negative_liquidation_size():
    provider = OKXMarketDataProvider()
    payloads = {
        "/api/v5/public/funding-rate": {"data": [{"fundingRate": "0.0001", "ts": "1735689600000"}]},
        "/api/v5/public/open-interest": {"data": [{"oiCcy": "100.5", "oi": "10050", "ts": "1735689600000"}]},
        "/api/v5/market/books": {
            "data": [{"bids": [["100", "10"]], "asks": [["101", "5"]]}],
        },
        "/api/v5/public/liquidation-orders": {
            "data": [{"details": [{"posSide": "long", "sz": "-1"}]}],
        },
    }
    with patch.object(provider, "_get_json", side_effect=lambda path, _params: payloads[path]):
        with pytest.raises(OKXMarketDataError, match="invalid liquidation size"):
            provider.fetch_derivatives_metrics("BTCUSDT")
