from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from atlas.api import app as atlas_api
from atlas.api.app import create_app
from atlas.market_data.database import AtlasMarketDataDatabase


def _request(app, path: str, headers: dict[str, str] | None = None):
    async def run():
        sent = []
        parsed = urlsplit(path)
        raw_headers = [
            (key.lower().encode(), value.encode()) for key, value in (headers or {}).items()
        ]
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": parsed.path,
            "raw_path": parsed.path.encode(),
            "query_string": parsed.query.encode(),
            "headers": raw_headers,
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8766),
        }
        body_sent = False

        async def receive():
            nonlocal body_sent
            if body_sent:
                return {"type": "http.request", "body": b"", "more_body": False}
            body_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        await app(scope, receive, send)
        status = next(item["status"] for item in sent if item["type"] == "http.response.start")
        body = b"".join(
            item.get("body", b"") for item in sent if item["type"] == "http.response.body"
        )
        return status, json.loads(body or b"{}")

    return asyncio.run(run())


def _valid_clock_gate() -> dict:
    return {
        "schema": "atlas.clock-authority.ingestion-gate.v1",
        "status": "PASS_FOR_LOCAL_TIMESTAMPING",
        "timestamp_ingestion_allowed": True,
        "journal_integrity": "VALID",
        "broken_sequence": None,
        "authority_policy_status": "PASS_FOR_LOCAL_TIMESTAMPING",
        "reasons": [],
        "cycle_age_seconds": 1,
        "max_cycle_age_seconds": 60,
        "journal_records_verified": 5,
        "consensus": {
            "uncertainty_ms": 10,
            "independent_groups": 2,
            "verified_independent_groups": 2,
            "accepted_sources": ["ntp-a", "ntp-b"],
        },
        "pit_certified": False,
        "execution_authorized": False,
        "live_trading_enabled": False,
    }


def _integration_ticker_payload(venue: str, symbol: str) -> dict:
    # Synthetic test values only; never treat this multiplier as production metadata.
    payload = {
        "symbol": symbol,
        "mark_price": "100",
        "index_price": "99.9",
        "funding_rate": "0.0001",
        "open_interest": "25",
        "next_funding_time_ms": None,
    }
    if venue in {"bitget", "okx"}:
        payload["open_interest_unit"] = "BASE_ASSET"
    elif venue in {"gate", "mexc"}:
        payload["open_interest_unit"] = "CONTRACTS"
        payload["contract_size_base"] = "0.01"
    # KuCoin intentionally omits the unit: the consumer must fail closed.
    return payload


def _insert_ticker(path, venue: str, symbol: str, now: datetime) -> None:
    store = AtlasMarketDataDatabase(path)
    observed = now - timedelta(milliseconds=500)
    available = now - timedelta(milliseconds=300)
    received = now - timedelta(milliseconds=200)
    store.insert_event(
        {
            "event_id": f"{venue}-btc-ticker",
            "venue": venue,
            "symbol": symbol,
            "market_type": "PERPETUAL",
            "kind": "TICKER",
            "exchange_ts_ms": int(observed.timestamp() * 1000),
            "received_at": received.isoformat(),
            "available_at": available.isoformat(),
            "observed_at": observed.isoformat(),
            "source": f"{venue}.integration-test",
            "payload": _integration_ticker_payload(venue, symbol),
            "schema_version": 1,
            "is_backfill": False,
            "raw_payload_hash": "b" * 64,
            "clock_authority_evidence_id": "clock-evidence-test-0002",
        }
    )


def test_market_events_endpoint_requires_dedicated_readonly_bearer(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_READONLY_TOKEN", "r" * 40)
    app = create_app(api_token="a" * 40, data_dir=tmp_path)
    status, _payload = _request(
        app, "/api/v1/market-data/events?symbol=BTCUSDT&market_type=PERPETUAL"
    )
    assert status == 401


@pytest.mark.parametrize(
    ("venue", "provider_symbol"),
    [
        ("bitget", "BTCUSDT"),
        ("gate", "BTC_USDT"),
        ("kucoin", "XBTUSDTM"),
        ("mexc", "BTC_USDT"),
        ("okx", "BTC-USDT-SWAP"),
    ],
)
def test_market_events_endpoint_maps_only_approved_venues(
    tmp_path, monkeypatch, venue, provider_symbol
):
    monkeypatch.setenv("ATLAS_READONLY_TOKEN", "r" * 40)
    monkeypatch.setattr(
        atlas_api, "_evaluate_clock_authority_ingestion_gate", lambda _path: _valid_clock_gate()
    )
    now = datetime.now(UTC)
    _insert_ticker(tmp_path / "atlas_market_data.sqlite3", venue, provider_symbol, now)
    app = create_app(api_token="a" * 40, data_dir=tmp_path)
    status, payload = _request(
        app,
        "/api/v1/market-data/events?symbol=BTCUSDT&market_type=PERPETUAL&kind=TICKER",
        headers={"Authorization": "Bearer " + "r" * 40},
    )
    assert status == 200
    assert payload["schema"] == "atlas.market-events.read.v1"
    assert payload["venues"] == [venue]
    assert payload["events"][0]["symbol"] == provider_symbol
    assert payload["events"][0]["pit_candidate"] is True
    assert payload["events"][0]["raw_payload_hash"] == "b" * 64
    assert payload["events"][0]["clock_authority_evidence_id"] == "clock-evidence-test-0002"
    assert payload["risk_authorized"] is False
    assert payload["execution_authorized"] is False


def test_market_events_endpoint_marks_missing_lineage_not_pit_candidate(tmp_path, monkeypatch):
    monkeypatch.setattr(
        atlas_api, "_evaluate_clock_authority_ingestion_gate", lambda _path: _valid_clock_gate()
    )
    path = tmp_path / "atlas_market_data.sqlite3"
    store = AtlasMarketDataDatabase(path)
    event = {
        "event_id": "legacy-no-lineage", "venue": "bitget", "symbol": "BTCUSDT",
        "market_type": "PERPETUAL", "kind": "TICKER",
        "received_at": datetime.now(UTC).isoformat(),
        "available_at": datetime.now(UTC).isoformat(),
        "observed_at": datetime.now(UTC).isoformat(), "source": "legacy.fixture",
        "payload": {"open_interest": "25", "open_interest_unit": "BASE_ASSET"},
        "schema_version": 1, "is_backfill": False,
    }
    store.insert_event(event)
    status, payload = _request(
        create_app(data_dir=tmp_path),
        "/api/v1/market-data/events?symbol=BTCUSDT&market_type=PERPETUAL&kind=TICKER",
    )
    assert status == 200
    item = payload["events"][0]
    assert item["pit_candidate"] is False
    assert "RAW_PAYLOAD_HASH_MISSING_OR_INVALID" in item["pit_rejection_reasons"]
    assert "CLOCK_AUTHORITY_EVIDENCE_ID_MISSING" in item["pit_rejection_reasons"]
    assert payload["risk_authorized"] is False
    assert payload["execution_authorized"] is False


def test_market_events_endpoint_excludes_bybit_and_binance(tmp_path):
    app = create_app(data_dir=tmp_path)
    for venue in ("bybit", "binance"):
        status, _payload = _request(
            app,
            f"/api/v1/market-data/events?symbol=BTCUSDT&market_type=PERPETUAL&venue={venue}",
        )
        assert status == 422


def test_market_events_endpoint_is_read_only_when_store_is_missing(tmp_path):
    app = create_app(data_dir=tmp_path)
    status, payload = _request(
        app, "/api/v1/market-data/events?symbol=BTCUSDT&market_type=PERPETUAL"
    )
    assert status == 503
    assert payload["status"] == "NOT_INITIALIZED"
    assert not (tmp_path / "atlas_market_data.sqlite3").exists()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("venue", "provider_symbol"),
    [
        ("bitget", "BTCUSDT"),
        ("gate", "BTC_USDT"),
        ("kucoin", "XBTUSDTM"),
        ("mexc", "BTC_USDT"),
        ("okx", "BTC-USDT-SWAP"),
    ],
)
async def test_real_atlas_api_to_chartanalyzer_adapter_contract(
    tmp_path, monkeypatch, venue, provider_symbol
):
    backend = os.getenv("ATLAS_CHARTANALYZER_BACKEND", "").strip()
    if not backend or not (Path(backend) / "app" / "market_data" / "atlas_futures.py").is_file():
        pytest.skip("set ATLAS_CHARTANALYZER_BACKEND to run cross-repository integration")
    monkeypatch.setenv("APP_SECRET", "s" * 40)
    sys.path.insert(0, backend)
    try:
        from app.market_data.atlas_futures import AtlasFuturesEventAdapter
        from app.market_data.futures import FuturesMarketDataError
    except ModuleNotFoundError as exc:
        pytest.skip(f"ChartAnalyzer integration dependencies unavailable: {exc.name}")

    monkeypatch.setenv("ATLAS_READONLY_TOKEN", "r" * 40)
    monkeypatch.setattr(
        atlas_api,
        "_evaluate_clock_authority_ingestion_gate",
        lambda _path: _valid_clock_gate(),
    )
    _insert_ticker(
        tmp_path / "atlas_market_data.sqlite3", venue, provider_symbol, datetime.now(UTC)
    )
    api = create_app(api_token="a" * 40, data_dir=tmp_path)
    httpx = pytest.importorskip("httpx")
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api),
        base_url="http://127.0.0.1",
    )
    adapter = AtlasFuturesEventAdapter(
        client,
        base_url="http://127.0.0.1/api/v1/market-data/events",
        token="r" * 40,
    )
    try:
        if venue == "kucoin":
            with pytest.raises(FuturesMarketDataError, match="no supported unit"):
                await adapter.fetch_overview("BTCUSDT")
            return
        overview = await adapter.fetch_overview("BTCUSDT")
    finally:
        await client.aclose()
    assert overview.symbol == "BTCUSDT"
    assert overview.provider == f"atlas_market_data:{venue}"
    if venue in {"gate", "mexc"}:
        assert overview.open_interest == 0.25
        assert overview.open_interest_value == 25
    else:
        assert overview.open_interest == 25
        assert overview.open_interest_value == 2500


def _candle_event(event_id: str, *, close: str = "100") -> dict:
    now = datetime.now(UTC)
    observed = now - timedelta(seconds=2)
    available = now - timedelta(seconds=1)
    received = now - timedelta(milliseconds=500)
    return {
        "event_id": event_id,
        "venue": "bitget",
        "symbol": "BTCUSDT",
        "market_type": "PERPETUAL",
        "kind": "CANDLE",
        "exchange_ts_ms": int(observed.timestamp() * 1000),
        "received_at": received.isoformat(),
        "available_at": available.isoformat(),
        "observed_at": observed.isoformat(),
        "source": "bitget.partition-test",
        "payload": {"close": close},
        "schema_version": 1,
        "is_backfill": False,
        "raw_payload_hash": "c" * 64,
        "clock_authority_evidence_id": "clock-evidence-test-0003",
    }


def test_market_events_endpoint_reads_partitions_readonly_and_deduplicates(tmp_path, monkeypatch):
    monkeypatch.setattr(
        atlas_api,
        "_evaluate_clock_authority_ingestion_gate",
        lambda _path: _valid_clock_gate(),
    )
    primary = AtlasMarketDataDatabase(tmp_path / "atlas_market_data.sqlite3")
    archive = AtlasMarketDataDatabase(tmp_path / "archive.sqlite3")
    duplicate = _candle_event("partition-duplicate")
    primary.insert_event(duplicate)
    archive.insert_event(duplicate)
    archive.insert_event(_candle_event("archive-only"))
    (tmp_path / "atlas_market_data_partition_manifest.json").write_text(
        json.dumps(
            {
                "schema": "atlas_market_data_partition_manifest_v1",
                "partitions": [
                    {"path": "atlas_market_data.sqlite3", "read_only_archive": False},
                    {"path": "archive.sqlite3", "read_only_archive": True},
                ],
            }
        ),
        encoding="utf-8",
    )
    status, payload = _request(
        create_app(data_dir=tmp_path),
        "/api/v1/market-data/events?symbol=BTCUSDT&market_type=PERPETUAL&kind=CANDLE",
    )
    assert status == 200
    assert payload["data_store_mode"] == "PARTITIONED_READ_ONLY"
    assert payload["partition_count"] == 2
    assert payload["total_matching"] == 2
    assert {row["event_id"] for row in payload["events"]} == {"partition-duplicate", "archive-only"}
    assert primary.integrity_check() == "ok"
    assert archive.integrity_check() == "ok"


def test_market_events_endpoint_fails_closed_on_partition_event_conflict(tmp_path, monkeypatch):
    monkeypatch.setattr(
        atlas_api,
        "_evaluate_clock_authority_ingestion_gate",
        lambda _path: _valid_clock_gate(),
    )
    primary = AtlasMarketDataDatabase(tmp_path / "atlas_market_data.sqlite3")
    archive = AtlasMarketDataDatabase(tmp_path / "archive.sqlite3")
    primary.insert_event(_candle_event("partition-conflict", close="100"))
    archive.insert_event(_candle_event("partition-conflict", close="101"))
    (tmp_path / "atlas_market_data_partition_manifest.json").write_text(
        json.dumps(
            {
                "schema": "atlas_market_data_partition_manifest_v1",
                "partitions": [
                    {"path": "atlas_market_data.sqlite3", "read_only_archive": False},
                    {"path": "archive.sqlite3", "read_only_archive": True},
                ],
            }
        ),
        encoding="utf-8",
    )
    status, payload = _request(
        create_app(data_dir=tmp_path),
        "/api/v1/market-data/events?symbol=BTCUSDT&market_type=PERPETUAL&kind=CANDLE",
    )
    assert status == 503
    assert payload["status"] == "UNAVAILABLE"
    assert payload["risk_authorized"] is False
    assert payload["execution_authorized"] is False
