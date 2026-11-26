from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from atlas.market_data.okx import OKXMarketDataError, OKXMarketDataProvider


def _response(payload: dict) -> MagicMock:
    response = MagicMock()
    response.__enter__.return_value.read.return_value = __import__("json").dumps(payload).encode()
    return response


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
        "/api/v5/public/funding-rate": {"data": [{"fundingRate": "0.0001"}]},
        "/api/v5/public/open-interest": {"data": [{"oiCcy": "100.5", "oi": "10050"}]},
        "/api/v5/market/books": {"data": [{"bids": [["100", "10"]], "asks": [["100", "5"]]}]},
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
    assert metrics["order_flow_imbalance"] == pytest.approx(1 / 3)
    assert metrics["liquidation_imbalance"] == pytest.approx(0.5)
    assert metrics["liquidation_count"] == 2
