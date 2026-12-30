import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from atlas_edge.collector import SHARD_SIZE, shard_symbols
from atlas_edge.domain import EventKind, MarketEvent, MarketType
from atlas_edge.mexc_rest_fallback import build_snapshot_event
from atlas_edge.storage import EventStore


def test_mexc_rest_fallback_snapshot_preserves_point_in_time_clocks():
    now = datetime.now(timezone.utc)
    received = now.isoformat(timespec="milliseconds")
    exchange_ms = int((now - timedelta(milliseconds=180)).timestamp() * 1000)
    book = {
        "exchange_ts_ms": exchange_ms,
        "sequence": "123456",
        "bids": [["100", "2"]],
        "asks": [["101", "3"]],
    }

    event = build_snapshot_event("BTC_USDT", book, received_at=received)
    payload = json.loads(event.payload_json)

    assert event.venue == "mexc"
    assert event.kind == EventKind.ORDERBOOK
    assert event.market_type == MarketType.PERPETUAL
    assert event.source == "mexc.rest.fallback_orderbook.v1"
    assert event.sequence == "123456"
    assert event.snapshot_id == payload["snapshot_id"]
    assert event.observed_at < event.available_at == event.received_at
    assert event.is_backfill is False
    assert payload["sequence_valid"] is False
    assert payload["snapshot_type"] == "REST_FALLBACK"


def test_mexc_sessions_are_sharded_to_reduce_subscription_bursts():
    assert SHARD_SIZE["mexc"] == 7
    assert shard_symbols([f"S{i}" for i in range(14)], SHARD_SIZE["mexc"]) == [
        [f"S{i}" for i in range(7)],
        [f"S{i}" for i in range(7, 14)],
    ]


def test_repeated_rejected_event_creates_only_one_quality_issue(tmp_path):
    store = EventStore(Path(tmp_path) / "quality-idempotency.sqlite3")
    now = datetime.now(timezone.utc)
    old = now - timedelta(seconds=10)
    event = MarketEvent.create(
        venue="mexc",
        symbol="BTC_USDT",
        market_type=MarketType.PERPETUAL,
        kind=EventKind.ORDERBOOK,
        payload={"bids": [["100", "1"]], "asks": [["101", "1"]]},
        exchange_ts_ms=int(old.timestamp() * 1000),
        source="unit-test",
        observed_at=old.isoformat(timespec="milliseconds"),
        available_at=old.isoformat(timespec="milliseconds"),
        received_at=now.isoformat(timespec="milliseconds"),
    )

    first = store.append_many([event], max_age_ms=1000)
    second = store.append_many([event], max_age_ms=1000)
    assert first[0]["accepted"] is False
    assert "STALE_EVENT" in first[0]["reasons"]
    assert second[0]["accepted"] is False

    with store.connect() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM quality_issues WHERE event_id=? AND code='STALE_EVENT'",
            (event.event_id,),
        ).fetchone()[0] == 1


def test_null_event_quality_issues_are_deduplicated_by_details(tmp_path):
    store = EventStore(Path(tmp_path) / "quality-null-idempotency.sqlite3")
    details = {"venue": "mexc", "symbol": "BTC_USDT", "reason": "zero_trade"}
    store.record_quality(None, ["ZERO_SIZE_TRADE_IGNORED"], details)
    store.record_quality(None, ["ZERO_SIZE_TRADE_IGNORED"], details)
    store.record_quality(None, ["ZERO_SIZE_TRADE_IGNORED"], {"venue": "mexc", "symbol": "ETH_USDT", "reason": "zero_trade"})
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM quality_issues WHERE code='ZERO_SIZE_TRADE_IGNORED'").fetchone()[0] == 2