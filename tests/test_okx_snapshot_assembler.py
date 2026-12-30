from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV
from atlas.market_data.okx_snapshot import OKXSnapshotAssembler


class FakeOKXProvider:
    def __init__(self):
        self.now = datetime.now(UTC)
        self.instrument_id = "BTC-USDT-SWAP"
        self.requested_paths = []

    def _instrument_id(self, symbol):
        assert symbol.upper().replace("/", "") == "BTCUSDT"
        return self.instrument_id

    def fetch_ohlcv(self, symbol, timeframe, limit):
        assert symbol == self.instrument_id
        assert timeframe == "1m"
        assert limit == 30
        received = datetime.now(UTC)
        return [
            OHLCV(
                timestamp=self.now - timedelta(minutes=30 - index) - timedelta(seconds=1),
                open=Decimal("100"),
                high=Decimal("102"),
                low=Decimal("99"),
                close=Decimal("101"),
                volume=Decimal("10"),
                symbol=self.instrument_id,
                timeframe=timeframe,
                source="okx",
                source_event_id=f"okx:linear:{self.instrument_id}:1m:{index}",
                received_at=received,
                timestamp_precision="ms",
                raw_payload_hash="a" * 64,
            )
            for index in range(30)
        ]

    def fetch_position_tier_observation(self, symbol, *, td_mode="isolated"):
        import hashlib
        import json

        payload = {
            "code": "0",
            "msg": "",
            "data": [{
                "tier": "1", "minSz": "0", "maxSz": "100",
                "mmr": "0.005", "imr": "0.01", "maxLever": "100",
                "instFamily": "BTC-USDT",
            }],
        }
        return {
            "schema": "apex.risk-tier-observation.v1",
            "observation_kind": "LOCAL_CONFIG_OBSERVATION",
            "provider": "okx",
            "symbol": self.instrument_id,
            "endpoint": "/api/v5/public/position-tiers",
            "td_mode": td_mode,
            "received_at": datetime.now(UTC).isoformat(),
            "raw_payload_hash": hashlib.sha256(json.dumps(
                payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")).hexdigest(),
            "raw_payload": payload,
        }

    def _get_json(self, path, params):
        self.requested_paths.append((path, dict(params)))
        now_ms = int(self.now.timestamp() * 1000)
        payloads = {
            "/api/v5/public/mark-price": {
                "code": "0", "data": [{"markPx": "101.0", "ts": str(now_ms - 2000)}]
            },
            "/api/v5/market/index-tickers": {
                "code": "0", "data": [{"idxPx": "101.2", "ts": str(now_ms - 2000)}]
            },
            "/api/v5/public/funding-rate": {
                "code": "0",
                "data": [{
                    "fundingRate": "0.0001",
                    # Settlement is intentionally eight hours old; it is not
                    # the current observation timestamp.
                    "fundingTime": str(now_ms - 8 * 60 * 60 * 1000),
                    "nextFundingTime": str(now_ms + 8 * 60 * 60 * 1000),
                    "ts": str(now_ms - 2000),
                }],
            },
            "/api/v5/public/open-interest": {
                "code": "0",
                "data": [{"oiCcy": "1234.5", "ts": str(now_ms - 5 * 60 * 1000)}],
            },
        }
        return payloads[path]


def test_okx_snapshot_exports_source_timestamps_and_conservative_availability():
    provider = FakeOKXProvider()
    export = OKXSnapshotAssembler(provider).fetch("BTCUSDT", "1m", 30)

    assert export.provider == "okx"
    assert export.symbol == "BTC-USDT-SWAP"
    assert export.domain == "CRYPTO_FUTURES"
    assert len(export.canonical_json) > 1000

    import json

    document = json.loads(export.canonical_json)
    assert document["scope"]["provider"] == "okx"
    assert len(document["evidence"]) == 34
    assert document["payload"]["risk_tiers"] == []
    assert document["payload"]["open_interest_unit"] == "BASE_ASSET"
    local_tiers = document["payload"]["risk_tier_observation"]
    assert local_tiers["schema"] == "apex.risk-tier-observation.v1"
    assert local_tiers["observation_kind"] == "LOCAL_CONFIG_OBSERVATION"
    assert "observed_at" not in local_tiers
    assert "source_event_id" not in local_tiers
    assert all(item["available_at"] >= item["observed_at"] for item in document["evidence"])
    assert all(item["received_at"] >= item["available_at"] for item in document["evidence"])
    timestamp_kinds = {item["key"]: item["source_timestamp_kind"] for item in document["evidence"]}
    assert timestamp_kinds["mark_price"] == "provider_event_time"
    assert timestamp_kinds["index_price"] == "provider_event_time"
    assert timestamp_kinds["funding_rate"] == "provider_event_time"
    assert timestamp_kinds["open_interest"] == "provider_event_time"
    assert all(
        timestamp_kinds[f"candles[{index}]"] == "source_row_timestamp"
        for index in range(30)
    )
    # Historical candle rows are first known to this process at fetch time;
    # their source open/close times must never be reused as historical availability.
    candle_evidence = [item for item in document["evidence"] if item["key"].startswith("candles[")]
    assert all(item["available_at"] == item["received_at"] for item in candle_evidence)
    assert all(item["available_at"] > item["observed_at"] for item in candle_evidence)
    funding = next(item for item in document["evidence"] if item["key"] == "funding_rate")
    assert funding["observed_at"] < funding["available_at"]
    assert funding["available_at"] == funding["received_at"]
    # Use the provider's data-return timestamp, never the stale settlement clock.
    assert abs(
        (datetime.fromisoformat(funding["observed_at"]) - provider.now).total_seconds()
    ) <= 3


def test_okx_snapshot_rejects_contract_count_when_oi_ccy_is_missing():
    provider = FakeOKXProvider()
    original_get_json = provider._get_json

    def contract_count_only(path, params):
        payload = original_get_json(path, params)
        if path == "/api/v5/public/open-interest":
            payload["data"][0].pop("oiCcy", None)
            payload["data"][0]["oi"] = "98765"
        return payload

    provider._get_json = contract_count_only
    with pytest.raises(ValueError, match="refusing contract-count fallback"):
        OKXSnapshotAssembler(provider).fetch("BTCUSDT", "1m", 30)


def test_okx_snapshot_rejects_future_source_observation():
    provider = FakeOKXProvider()
    provider._get_json = lambda path, params: (
        {
            "code": "0",
            "data": [{
                "markPx": "101.0",
                "ts": str(int((datetime.now(UTC) + timedelta(seconds=2)).timestamp() * 1000)),
            }],
        }
        if path == "/api/v5/public/mark-price"
        else FakeOKXProvider._get_json(provider, path, params)
    )
    with pytest.raises(ValueError, match="future-dated"):
        OKXSnapshotAssembler(provider).fetch("BTCUSDT", "1m", 30)


def test_okx_snapshot_rejects_subsecond_future_clock_skew():
    provider = FakeOKXProvider()
    original_get_json = provider._get_json

    def slightly_future_mark(path, params):
        payload = original_get_json(path, params)
        if path == "/api/v5/public/mark-price":
            payload["data"][0]["ts"] = str(
                int((datetime.now(UTC) + timedelta(milliseconds=500)).timestamp() * 1000)
            )
        return payload

    provider._get_json = slightly_future_mark
    with pytest.raises(ValueError, match="future-dated"):
        OKXSnapshotAssembler(provider).fetch("BTCUSDT", "1m", 30)


def test_derivative_endpoint_receipt_clocks_are_captured_independently():
    import json
    from time import sleep

    provider = FakeOKXProvider()
    original_get_json = provider._get_json

    def delayed_get_json(path, params):
        if path == "/api/v5/market/index-tickers":
            sleep(0.05)
        return original_get_json(path, params)

    provider._get_json = delayed_get_json
    export = OKXSnapshotAssembler(provider).fetch("BTCUSDT", "1m", 30)
    evidence = {item["key"]: item for item in json.loads(export.canonical_json)["evidence"]}

    assert evidence["index_price"]["received_at"] > evidence["mark_price"]["received_at"]
    assert evidence["index_price"]["available_at"] == evidence["index_price"]["received_at"]
    assert evidence["mark_price"]["available_at"] == evidence["mark_price"]["received_at"]


def test_default_snapshot_provider_uses_bounded_15_second_timeout():
    assembler = OKXSnapshotAssembler()
    assert assembler.provider.timeout_seconds == 15.0


def test_okx_snapshot_rejects_stale_funding_data_timestamp():
    provider = FakeOKXProvider()
    original_get_json = provider._get_json

    def stale_funding(path, params):
        payload = original_get_json(path, params)
        if path == "/api/v5/public/funding-rate":
            payload["data"][0]["ts"] = str(
                int((provider.now - timedelta(seconds=120)).timestamp() * 1000)
            )
        return payload

    provider._get_json = stale_funding
    with pytest.raises(ValueError, match="funding observation is stale"):
        OKXSnapshotAssembler(provider).fetch("BTCUSDT", "1m", 30)


def test_operational_metadata_can_be_skipped_for_high_coverage_collection():
    import json

    provider = FakeOKXProvider()
    provider.fetch_position_tier_observation = lambda *args, **kwargs: (
        pytest.fail("position tiers must not be fetched in compact collection mode")
    )
    provider.fetch_contract_spec_observation = lambda *args, **kwargs: (
        pytest.fail("contract metadata must not be fetched in compact collection mode")
    )

    export = OKXSnapshotAssembler(provider).fetch(
        "BTCUSDT", "1m", 30, include_operational_metadata=False
    )
    payload = json.loads(export.canonical_json)["payload"]
    assert "risk_tier_observation" not in payload
    assert "contract_spec_observation" not in payload


class BulkFakeOKXProvider(FakeOKXProvider):
    def _get_json(self, path, params):
        self.requested_paths.append((path, dict(params)))
        now_ms = int(self.now.timestamp() * 1000)
        if path == "/api/v5/public/mark-price" and "instId" not in params:
            return {"code": "0", "data": [{
                "instId": self.instrument_id, "instType": "SWAP",
                "markPx": "101.0", "ts": str(now_ms - 2000),
            }]}
        if path == "/api/v5/market/index-tickers" and "quoteCcy" in params:
            return {"code": "0", "data": [{
                "instId": "BTC-USDT", "idxPx": "101.2", "ts": str(now_ms - 2000),
            }]}
        if path == "/api/v5/public/open-interest" and "instId" not in params:
            return {"code": "0", "data": [{
                "instId": self.instrument_id, "instType": "SWAP",
                "oiCcy": "1234.5", "ts": str(now_ms - 5000),
            }]}
        self.requested_paths.pop()
        return super()._get_json(path, params)


def test_bulk_context_replaces_three_per_market_derivative_requests():
    import json

    provider = BulkFakeOKXProvider()
    assembler = OKXSnapshotAssembler(provider)
    context = assembler.fetch_bulk_context()
    export = assembler.fetch(
        "BTCUSDT", "1m", 30,
        include_operational_metadata=False,
        bulk_context=context,
    )
    document = json.loads(export.canonical_json)
    assert len(document["evidence"]) == 34
    assert {path for path, _ in provider.requested_paths} == {
        "/api/v5/public/mark-price",
        "/api/v5/market/index-tickers",
        "/api/v5/public/open-interest",
        "/api/v5/public/funding-rate",
    }
    assert len(provider.requested_paths) == 4
    assert document["payload"]["funding_rate"] == "0.0001"


def test_okx_snapshot_rejects_open_interest_older_than_its_field_budget():
    provider = FakeOKXProvider()
    original_get_json = provider._get_json

    def stale_open_interest(path, params):
        payload = original_get_json(path, params)
        if path == "/api/v5/public/open-interest":
            payload["data"][0]["ts"] = str(
                int((provider.now - timedelta(seconds=361)).timestamp() * 1000)
            )
        return payload

    provider._get_json = stale_open_interest
    with pytest.raises(ValueError, match="interest observation is stale"):
        OKXSnapshotAssembler(provider).fetch("BTCUSDT", "1m", 30)
