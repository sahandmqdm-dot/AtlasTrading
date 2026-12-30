from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from atlas.market_data.bybit import BybitMarketDataError, BybitMarketDataProvider


def _response(payload: dict) -> MagicMock:
    response = MagicMock()
    response.__enter__.return_value.read.return_value = __import__("json").dumps(payload).encode()
    return response


def test_bybit_receipt_clock_is_captured_after_body_read_before_json_decode(monkeypatch):
    expected = datetime(2026, 12, 19, tzinfo=UTC)
    state = {"body_read": False, "clock_captured": False}
    response = MagicMock()

    def read_body():
        state["body_read"] = True
        return b'{"retCode":0}'

    response.__enter__.return_value.read.side_effect = read_body

    class Clock:
        @staticmethod
        def now(tz):
            assert state["body_read"] is True
            state["clock_captured"] = True
            return expected

    def decode(_raw):
        assert state["clock_captured"] is True
        return {"retCode": 0}

    monkeypatch.setattr("atlas.market_data.bybit.urlopen", lambda *args, **kwargs: response)
    monkeypatch.setattr("atlas.market_data.bybit.datetime", Clock)
    monkeypatch.setattr("atlas.market_data.bybit.json.loads", decode)

    payload = BybitMarketDataProvider()._get_json("/v5/market/time", {})
    assert payload.received_at == expected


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
                    {"symbol": "BTCUSDT", "quoteCoin": "USDT", "status": "Trading"},
                    {"symbol": "ETHUSDT", "quoteCoin": "USDT", "status": "Trading"},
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
                    {"symbol": "SOLUSDT", "quoteCoin": "USDT", "status": "Trading"},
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
                {"symbol": "BTCUSDT", "settleCoin": "USDT", "status": "Trading"},
                {"symbol": "BTCUSDC", "settleCoin": "USDC", "status": "Trading"},
                {"symbol": "OLDUSDT", "settleCoin": "USDT", "status": "Settling"},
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
    assert prices["mark_price"] == Decimal("100.5")
    assert prices["last_price"] == Decimal("101.0")
    assert prices["index_price"] == Decimal("100.2")
    assert isinstance(prices["mark_price"], Decimal)
    assert prices["source"] == "bybit"
    assert mocked.call_args.args[0] == "/v5/market/tickers"


def test_bybit_mark_price_exposes_response_provenance():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "time": 1735689600000,
        "result": {
            "list": [
                {
                    "symbol": "BTCUSDT",
                    "markPrice": "100.5",
                    "lastPrice": "101",
                    "indexPrice": "100.2",
                }
            ]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload):
        result = provider.fetch_mark_price("BTCUSDT")
    assert result["source_event_id"] is None
    assert result["observed_at"] == "2025-01-01T00:00:00+00:00"
    assert datetime.fromisoformat(result["received_at"]).tzinfo is not None
    assert result["timestamp_precision"] == "ms"
    assert len(result["raw_payload_hash"]) == 64
    assert result["endpoint"] == "/v5/market/tickers"
    assert result["source_timestamp_kind"] == "response_time"


def test_bybit_mark_price_rejects_mismatched_symbol():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "time": 1735689600000,
        "result": {
            "list": [
                {
                    "symbol": "ETHUSDT",
                    "markPrice": "100.5",
                    "lastPrice": "101",
                    "indexPrice": "100.2",
                }
            ]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(BybitMarketDataError, match="exactly one instrument"):
            provider.fetch_mark_price("BTCUSDT")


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


def test_funding_observations_separate_settlement_and_response_timestamps():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "time": 1735689605000,
        "result": {
            "list": [
                {"fundingRate": "0.0001", "fundingRateTimestamp": "1735689600000"},
                {"fundingRate": "-0.0002", "fundingRateTimestamp": "1735718400000"},
            ]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload):
        observations = provider.fetch_funding_observations("BTCUSDT", limit=2)
    assert len(observations) == 2
    first = observations[0]
    assert first.observed_at.isoformat() == "2025-01-01T00:00:00+00:00"
    assert first.response_observed_at.isoformat() == "2025-01-01T00:00:05+00:00"
    assert first.received_at.tzinfo is not None
    assert first.source_event_id.endswith("funding-settlement:1735689600000")
    assert first.timestamp_precision == "ms"
    assert len(first.raw_payload_hash) == 64
    assert observations[1].source_event_id != first.source_event_id


def test_funding_observation_hash_is_stable_for_identical_payloads():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "result": {"list": [{"fundingRate": "0.0001", "fundingRateTimestamp": "1735689600000"}]},
    }
    with patch.object(provider, "_get_json", return_value=payload):
        first = provider.fetch_funding_observations("BTCUSDT")
    with patch.object(provider, "_get_json", return_value=payload):
        second = provider.fetch_funding_observations("BTCUSDT")
    assert first[0].raw_payload_hash == second[0].raw_payload_hash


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


def test_bybit_linear_risk_tiers_are_normalized_and_keep_exchange_deduction():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "result": {
            "list": [
                {
                    "symbol": "BTCUSDT",
                    "id": 1,
                    "riskLimitValue": "100000",
                    "maintenanceMargin": "0.005",
                    "mmDeduction": "0",
                    "maxLeverage": "100",
                },
                {
                    "symbol": "BTCUSDT",
                    "id": 2,
                    "riskLimitValue": "200000",
                    "maintenanceMargin": "0.01",
                    "mmDeduction": "500",
                    "maxLeverage": "50",
                },
            ]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload) as mocked:
        tiers = provider.fetch_risk_tiers("BTC/USDT")
    assert len(tiers) == 2
    assert tiers[0].min_notional == 0
    assert tiers[0].max_notional == 100000
    assert tiers[1].min_notional == 100000
    assert tiers[1].max_notional == 200000
    assert tiers[1].maintenance_margin_deduction == 500
    assert tiers[1].max_leverage == 50
    assert tiers[1].source == "bybit"
    mocked.assert_called_once_with(
        "/v5/market/risk-limit", {"category": "linear", "symbol": "BTCUSDT"}
    )


def test_risk_tier_snapshot_keeps_exchange_observation_time_missing():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "result": {
            "list": [
                {
                    "symbol": "BTCUSDT",
                    "id": 1,
                    "riskLimitValue": "100000",
                    "maintenanceMargin": "0.005",
                    "mmDeduction": "0",
                    "maxLeverage": "100",
                }
            ]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload):
        snapshot = provider.fetch_risk_tier_snapshot("BTCUSDT")
    assert snapshot.observed_at is None
    assert snapshot.source_event_id is None
    assert snapshot.received_at.tzinfo is not None
    assert len(snapshot.raw_payload_hash) == 64
    assert snapshot.endpoint == "/v5/market/risk-limit"
    assert len(snapshot.tiers) == 1


def test_bybit_risk_tiers_reject_spot_invalid_symbol_and_mismatched_instrument():
    with pytest.raises(ValueError, match="linear futures"):
        BybitMarketDataProvider("spot").fetch_risk_tiers("BTCUSDT")
    provider = BybitMarketDataProvider("linear")
    with pytest.raises(ValueError):
        provider.fetch_risk_tiers("BTC USDT")
    with patch.object(
        provider,
        "_get_json",
        return_value={
            "retCode": 0,
            "result": {
                "list": [
                    {
                        "symbol": "ETHUSDT",
                        "id": 1,
                        "riskLimitValue": "100",
                        "maintenanceMargin": "0.01",
                        "mmDeduction": "0",
                        "maxLeverage": "20",
                    }
                ]
            },
        },
    ):
        with pytest.raises(BybitMarketDataError, match="do not match"):
            provider.fetch_risk_tiers("BTCUSDT")


def test_bybit_risk_tiers_reject_invalid_exchange_deduction():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "result": {
            "list": [
                {
                    "symbol": "BTCUSDT",
                    "id": 1,
                    "riskLimitValue": "100000",
                    "maintenanceMargin": "0.005",
                    "mmDeduction": "NaN",
                    "maxLeverage": "100",
                }
            ]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(BybitMarketDataError, match="maintenance deduction"):
            provider.fetch_risk_tiers("BTCUSDT")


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
    assert metrics["funding_rate"] == Decimal("0.00015")
    assert metrics["open_interest"] == Decimal("25000")
    assert isinstance(metrics["funding_rate"], Decimal)
    assert isinstance(metrics["open_interest"], Decimal)
    assert metrics["timestamp"] == "2025-01-01T00:00:00+00:00"
    assert metrics["source"] == "bybit"
    mocked.assert_called_once_with(
        "/v5/market/tickers", {"category": "linear", "symbol": "BTCUSDT"}
    )


def test_bybit_current_derivatives_metrics_exposes_response_provenance():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "time": 1735689600000,
        "result": {
            "list": [
                {
                    "symbol": "BTCUSDT",
                    "fundingRate": "0.0001",
                    "openInterest": "1234",
                }
            ]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload):
        result = provider.fetch_current_derivatives_metrics("BTCUSDT")
    assert result["source_event_id"] is None
    assert result["observed_at"] == result["timestamp"]
    assert result["source_timestamp_kind"] == "response_time"
    assert len(result["raw_payload_hash"]) == 64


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


def test_bybit_ohlcv_preserves_source_row_identity_receive_time_and_raw_hash():
    payload = {
        "retCode": 0,
        "result": {
            "list": [
                ["1735689600000", "99", "102", "98", "101", "10", "1000"],
            ]
        },
    }
    provider = BybitMarketDataProvider("linear")
    with patch("atlas.market_data.bybit.urlopen", return_value=_response(payload)):
        candle = provider.fetch_ohlcv("BTCUSDT", "1m", 1)[0]

    assert candle.source_event_id == "bybit:linear:BTCUSDT:1:1735689600000"
    assert candle.received_at is not None
    assert candle.received_at.tzinfo is not None
    assert candle.timestamp_precision == "ms"
    assert len(candle.raw_payload_hash) == 64


def test_bybit_ohlcv_raw_hash_is_stable_for_identical_provider_payload():
    payload = {
        "retCode": 0,
        "result": {
            "list": [
                ["1735689600000", "99", "102", "98", "101", "10", "1000"],
            ]
        },
    }
    provider = BybitMarketDataProvider("linear")
    with patch("atlas.market_data.bybit.urlopen", return_value=_response(payload)):
        first = provider.fetch_ohlcv("BTCUSDT", "1m", 1)[0]
    with patch("atlas.market_data.bybit.urlopen", return_value=_response(payload)):
        second = provider.fetch_ohlcv("BTCUSDT", "1m", 1)[0]

    assert first.raw_payload_hash == second.raw_payload_hash
    assert first.source_event_id == second.source_event_id


def test_ohlcv_pagination_passes_start_and_end_milliseconds():
    from unittest.mock import patch

    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "result": {"list": [["1735689600000", "100", "102", "99", "101", "5", "500"]]},
    }
    with patch.object(provider, "_get_json", return_value=payload) as mocked:
        provider.fetch_ohlcv(
            "BTCUSDT",
            "1m",
            10,
            start_time_ms=1735689000000,
            end_time_ms=1735690200000,
        )
    mocked.assert_called_once_with(
        "/v5/market/kline",
        {
            "category": "linear",
            "symbol": "BTCUSDT",
            "interval": "1",
            "limit": "10",
            "start": "1735689000000",
            "end": "1735690200000",
        },
    )


def test_ohlcv_pagination_rejects_invalid_time_bounds():
    provider = BybitMarketDataProvider("linear")
    with pytest.raises(ValueError):
        provider.fetch_ohlcv("BTCUSDT", "1m", start_time_ms=0)
    with pytest.raises(ValueError):
        provider.fetch_ohlcv("BTCUSDT", "1m", start_time_ms=200, end_time_ms=100)
