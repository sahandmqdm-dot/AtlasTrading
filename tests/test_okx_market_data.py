from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from urllib.error import URLError

import pytest

from atlas.market_data.okx import (
    OKXMarketDataError,
    OKXMarketDataProvider,
    OKXTransientMarketDataError,
)


def _response(payload: dict) -> MagicMock:
    response = MagicMock()
    response.__enter__.return_value.read.return_value = __import__("json").dumps(payload).encode()
    return response


def test_okx_receipt_clock_is_captured_after_body_read_before_json_decode(monkeypatch):
    expected = datetime(2026, 12, 19, tzinfo=UTC)
    raw_response = b'{"code":"0"}'
    state = {"body_read": False, "clock_captured": False}
    response = MagicMock()

    def read_body(*_args):
        state["body_read"] = True
        return raw_response

    response.__enter__.return_value.read.side_effect = read_body

    class Clock:
        @staticmethod
        def now(tz):
            assert state["body_read"] is True
            state["clock_captured"] = True
            return expected

    def decode(_raw):
        assert state["clock_captured"] is True
        return {"code": "0"}

    monkeypatch.setattr("atlas.market_data.okx.urlopen", lambda *args, **kwargs: response)
    monkeypatch.setattr("atlas.market_data.okx.datetime", Clock)
    monkeypatch.setattr("atlas.market_data.okx.json.loads", decode)

    payload = OKXMarketDataProvider()._get_json("/api/v5/public/time")
    assert payload.received_at == expected
    assert payload.raw_body == raw_response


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


@pytest.mark.parametrize(
    "error, expected_detail",
    [
        (TimeoutError(), "TimeoutError: request timed out"),
        (URLError(""), "URLError: no transport detail supplied"),
    ],
)
def test_empty_transport_exception_still_reports_type_and_detail(error, expected_detail):
    provider = OKXMarketDataProvider()
    with patch("atlas.market_data.okx.urlopen", side_effect=error):
        with pytest.raises(OKXTransientMarketDataError) as raised:
            provider.fetch_ohlcv("BTCUSDT", "15m", limit=1)

    assert "/api/v5/market/candles" in str(raised.value)
    assert expected_detail in str(raised.value)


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


def test_clock_health_reports_midpoint_offset_and_rtt_uncertainty():
    provider = OKXMarketDataProvider()
    payload = {"code": "0", "data": [{"ts": str(int(datetime.now(UTC).timestamp() * 1000))}]}
    with patch.object(provider, "_get_json", return_value=payload):
        result = provider.clock_health()

    assert result["provider"] == "okx"
    assert result["status"] in {"MEASURED", "HIGH_RTT"}
    assert abs(float(result["offset_ms"])) < 1500
    assert float(result["round_trip_ms"]) >= 0
    # Both metrics are serialized to millisecond precision (3 decimals).
    # The serialized half-RTT values can differ by up to 0.00075 ms.
    assert float(result["uncertainty_ms"]) == pytest.approx(
        float(result["round_trip_ms"]) / 2, abs=0.00076
    )


def test_clock_health_rejects_invalid_provider_timestamp():
    provider = OKXMarketDataProvider()
    with patch.object(provider, "_get_json", return_value={"code": "0", "data": [{"ts": "bad"}]}):
        with pytest.raises(OKXMarketDataError, match="invalid timestamp"):
            provider.clock_health()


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
        "/api/v5/public/funding-rate": {"data": [{"fundingRate": "0.0001"}]},
        "/api/v5/public/open-interest": {"data": [{"oiCcy": "100.5", "oi": "10050"}]},
        "/api/v5/market/books": {"data": [{"bids": [["100", "10"]], "asks": [["99", "5"]]}]},
        "/api/v5/public/liquidation-orders": {"data": []},
    }
    with patch.object(provider, "_get_json", side_effect=lambda path, _params: payloads[path]):
        with pytest.raises(OKXMarketDataError, match="crossed or locked"):
            provider.fetch_derivatives_metrics("BTCUSDT")


def test_okx_derivatives_metrics_rejects_nonfinite_depth():
    provider = OKXMarketDataProvider()
    payloads = {
        "/api/v5/public/funding-rate": {"data": [{"fundingRate": "0.0001"}]},
        "/api/v5/public/open-interest": {"data": [{"oiCcy": "100.5", "oi": "10050"}]},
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
        "/api/v5/public/funding-rate": {"data": [{"fundingRate": "0.0001"}]},
        "/api/v5/public/open-interest": {"data": [{"oiCcy": "100.5", "oi": "10050"}]},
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


@pytest.mark.parametrize(
    "second_tier, message",
    [
        (
            {
                "tier": "1",
                "minSz": "1000.01",
                "maxSz": "2000",
                "mmr": "0.005",
                "imr": "0.02",
                "maxLever": "50",
                "instFamily": "BTC-USDT",
            },
            "overlapping or non-monotonic",
        ),
        (
            {
                "tier": "2",
                "minSz": "900",
                "maxSz": "2000",
                "mmr": "0.005",
                "imr": "0.02",
                "maxLever": "50",
                "instFamily": "BTC-USDT",
            },
            "overlapping or non-monotonic",
        ),
        (
            {
                "tier": "2",
                "minSz": "1000.01",
                "maxSz": "2000",
                "mmr": "0.003",
                "imr": "0.02",
                "maxLever": "50",
                "instFamily": "BTC-USDT",
            },
            "overlapping or non-monotonic",
        ),
        (
            {
                "tier": "2",
                "minSz": "1000.01",
                "maxSz": "2000",
                "mmr": "0.005",
                "imr": "0.009",
                "maxLever": "50",
                "instFamily": "BTC-USDT",
            },
            "overlapping or non-monotonic",
        ),
        (
            {
                "tier": "2",
                "minSz": "1000.01",
                "maxSz": "2000",
                "mmr": "0.005",
                "imr": "0.02",
                "maxLever": "125",
                "instFamily": "BTC-USDT",
            },
            "overlapping or non-monotonic",
        ),
        (
            {
                "tier": "2",
                "minSz": "1000.01",
                "maxSz": "2000",
                "mmr": "0.005",
                "imr": "0.02",
                "maxLever": "50",
                "instFamily": "ETH-USDT",
            },
            "invalid risk bounds",
        ),
    ],
)
def test_position_tiers_reject_overlapping_or_non_monotonic_exchange_data(second_tier, message):
    provider = OKXMarketDataProvider()
    payload = {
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
            },
            second_tier,
        ],
    }
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(OKXMarketDataError, match=message):
            provider.fetch_position_tiers("BTCUSDT")


def test_position_tiers_reject_non_finite_risk_bounds():
    provider = OKXMarketDataProvider()
    payload = {
        "code": "0",
        "data": [
            {
                "tier": "1",
                "minSz": "0",
                "maxSz": "NaN",
                "mmr": "0.004",
                "imr": "0.01",
                "maxLever": "100",
                "instFamily": "BTC-USDT",
            }
        ],
    }
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(OKXMarketDataError, match="invalid risk bounds"):
            provider.fetch_position_tiers("BTCUSDT")


def test_okx_position_tiers_are_explicit_local_config_observation_only():
    import hashlib
    import json

    provider = OKXMarketDataProvider()
    raw = {
        "code": "0",
        "msg": "",
        "data": [
            {
                "tier": "1",
                "minSz": "0",
                "maxSz": "100",
                "mmr": "0.005",
                "imr": "0.01",
                "maxLever": "100",
                "instFamily": "BTC-USDT",
            }
        ],
    }
    with patch.object(provider, "_get_json", return_value=raw) as mocked:
        result = provider.fetch_position_tier_observation("BTCUSDT")

    assert result["schema"] == "apex.risk-tier-observation.v1"
    assert result["observation_kind"] == "LOCAL_CONFIG_OBSERVATION"
    assert result["provider"] == "okx"
    assert result["symbol"] == "BTC-USDT-SWAP"
    assert result["endpoint"] == "/api/v5/public/position-tiers"
    assert result["td_mode"] == "isolated"
    assert result["raw_payload"] == raw
    assert (
        result["raw_payload_hash"]
        == hashlib.sha256(
            json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        ).hexdigest()
    )
    assert "observed_at" not in result
    assert "source_event_id" not in result
    assert mocked.call_args.args[0] == "/api/v5/public/position-tiers"


def test_okx_position_tier_observation_rejects_invalid_tier_ranges():
    provider = OKXMarketDataProvider()
    raw = {
        "code": "0",
        "msg": "",
        "data": [
            {
                "tier": "1",
                "minSz": "10",
                "maxSz": "5",
                "mmr": "0.005",
                "imr": "0.01",
                "maxLever": "100",
                "instFamily": "BTC-USDT",
            }
        ],
    }
    with patch.object(provider, "_get_json", return_value=raw):
        with pytest.raises(OKXMarketDataError, match="invalid or unordered"):
            provider.fetch_position_tier_observation("BTCUSDT")


def test_okx_contract_spec_is_captured_as_hashed_local_observation():
    provider = OKXMarketDataProvider()
    raw = {
        "code": "0",
        "msg": "",
        "data": [
            {
                "instId": "BTC-USDT-SWAP",
                "instType": "SWAP",
                "ctType": "linear",
                "ctVal": "0.01",
                "ctMult": "1",
                "ctValCcy": "BTC",
                "settleCcy": "USDT",
                "lotSz": "0.01",
                "minSz": "0.01",
                "tickSz": "0.1",
                "lever": "125",
                "state": "live",
            }
        ],
    }
    import hashlib
    import json

    with patch.object(provider, "_get_json", return_value=raw) as mocked:
        result = provider.fetch_contract_spec_observation("BTCUSDT")

    assert result["schema"] == "apex.contract-spec-observation.v1"
    assert result["observation_kind"] == "LOCAL_CONFIG_OBSERVATION"
    assert result["symbol"] == "BTC-USDT-SWAP"
    assert result["raw_payload"] == raw
    assert (
        result["raw_payload_hash"]
        == hashlib.sha256(
            json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        ).hexdigest()
    )
    assert "observed_at" not in result
    assert "source_event_id" not in result
    assert mocked.call_args.args[0] == "/api/v5/public/instruments"


def test_okx_contract_spec_rejects_inverse_or_non_live_instruments():
    provider = OKXMarketDataProvider()
    raw = {
        "code": "0",
        "msg": "",
        "data": [
            {
                "instId": "BTC-USDT-SWAP",
                "instType": "SWAP",
                "ctType": "inverse",
                "ctVal": "100",
                "ctMult": "1",
                "ctValCcy": "USD",
                "settleCcy": "BTC",
                "lotSz": "1",
                "minSz": "1",
                "tickSz": "0.1",
                "lever": "100",
                "state": "live",
            }
        ],
    }
    with patch.object(provider, "_get_json", return_value=raw):
        with pytest.raises(OKXMarketDataError, match="not a live USDT-settled linear swap"):
            provider.fetch_contract_spec_observation("BTCUSDT")


@pytest.mark.parametrize(
    "status_code, expected",
    [
        (408, OKXTransientMarketDataError),
        (429, OKXTransientMarketDataError),
        (503, OKXTransientMarketDataError),
        (403, OKXMarketDataError),
    ],
)
def test_retryable_http_statuses_are_classified_explicitly(status_code, expected):
    from email.message import Message
    from urllib.error import HTTPError

    provider = OKXMarketDataProvider()
    error = HTTPError(
        "https://www.okx.com/api/v5/public/time",
        status_code,
        "upstream failure",
        Message(),
        None,
    )
    with patch("atlas.market_data.okx.urlopen", side_effect=error):
        with pytest.raises(expected):
            provider.clock_health()


def test_cloudflare_403_is_reported_as_access_policy_not_timeout():
    from email.message import Message
    from urllib.error import HTTPError

    provider = OKXMarketDataProvider()
    headers = Message()
    headers["Server"] = "cloudflare"
    error = HTTPError("https://www.okx.com/api/v5/public/time", 403, "Forbidden", headers, None)
    with patch("atlas.market_data.okx.urlopen", side_effect=error):
        result = provider.health()
    assert result["status"] == "unavailable"
    assert "access denied by Cloudflare" in result["detail"]
    assert "regional access policy" in result["detail"]


def test_ohlcv_accepts_bounded_historical_window_and_uses_after_cursor():
    provider = OKXMarketDataProvider()
    payload = {
        "code": "0",
        "data": [
            ["1735689660000", "101", "103", "100", "102", "12", "11", "1100", "1"],
            ["1735689600000", "99", "102", "98", "101", "10", "9", "900", "1"],
        ],
    }
    with patch.object(provider, "_get_json", return_value=payload) as mocked:
        candles = provider.fetch_ohlcv(
            "BTCUSDT",
            "1m",
            10,
            start_time_ms=1735689600000,
            end_time_ms=1735689660000,
        )
    assert len(candles) == 2
    assert candles[0].timestamp == datetime(2025, 1, 1, tzinfo=UTC)
    assert mocked.call_args.args[0] == "/api/v5/market/history-candles"
    assert mocked.call_args.args[1]["after"] == "1735689660001"


def test_ohlcv_rejects_invalid_time_window():
    provider = OKXMarketDataProvider()
    with pytest.raises(ValueError):
        provider.fetch_ohlcv("BTCUSDT", "1m", start_time_ms=0)
    with pytest.raises(ValueError):
        provider.fetch_ohlcv("BTCUSDT", "1m", start_time_ms=200, end_time_ms=100)

def test_derivatives_metrics_rejects_contract_count_fallback_when_oi_ccy_missing():
    provider = OKXMarketDataProvider()
    payloads = {
        "/api/v5/public/funding-rate": {"data": [{"fundingRate": "0.0001"}]},
        # `oi` is deliberately present: it is a contract count, not base quantity.
        "/api/v5/public/open-interest": {"data": [{"oi": "10050"}]},
        "/api/v5/market/books": {
            "data": [{"bids": [["100", "10"]], "asks": [["101", "5"]]}],
        },
        "/api/v5/public/liquidation-orders": {"data": []},
    }
    with patch.object(provider, "_get_json", side_effect=lambda path, _params: payloads[path]):
        with pytest.raises(OKXMarketDataError, match="refusing contract-count fallback"):
            provider.fetch_derivatives_metrics("BTCUSDT")
