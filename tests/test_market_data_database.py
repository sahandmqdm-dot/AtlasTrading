from __future__ import annotations

import sqlite3

import pytest

from atlas.market_data.database import (
    AtlasMarketDataDatabase,
    MarketDataConflictError,
)
from atlas.research.ohlcv_store import OHLCVDatasetStore


def event(event_id: str = "evt-1", close: str = "100.25") -> dict:
    return {
        "event_id": event_id,
        "venue": "bitget",
        "symbol": "BTCUSDT",
        "market_type": "PERPETUAL",
        "kind": "ticker",
        "exchange_ts_ms": 1797800000000,
        "received_at": "2026-12-20T18:00:00+00:00",
        "available_at": "2026-12-20T18:00:00.010+00:00",
        "observed_at": "2026-12-20T18:00:00.005+00:00",
        "source": "public_ws",
        "payload": {"last": close},
        "schema_version": 1,
        "sequence": 7,
        "snapshot_id": "snap-1",
        "is_backfill": False,
        "raw_payload_hash": "a" * 64,
        "clock_authority_evidence_id": "clock-evidence-test-0001",
    }


def test_initializes_canonical_schema_and_wal(tmp_path):
    path = tmp_path / "atlas_market_data.sqlite3"
    store = AtlasMarketDataDatabase(path)
    OHLCVDatasetStore(path)

    assert store.integrity_check() == "ok"
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {
        "market_events",
        "instrument_catalog",
        "ingestion_batches",
        "transfer_receipts",
        "candles",
    } <= tables


def test_event_insert_is_idempotent_and_conflict_safe(tmp_path):
    store = AtlasMarketDataDatabase(tmp_path / "market.sqlite3")

    assert store.insert_event(event()) is True
    assert store.insert_event(event()) is False
    with pytest.raises(MarketDataConflictError):
        store.insert_event(event(close="101.00"))

    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM market_events").fetchone()[0] == 1


def test_clock_authority_evidence_migrates_additively_from_schema_v1(tmp_path):
    path = tmp_path / "legacy-market.sqlite3"
    store = AtlasMarketDataDatabase(path)
    with store.connect() as db:
        db.execute("ALTER TABLE market_events DROP COLUMN clock_authority_evidence_id")
        db.execute("UPDATE market_data_meta SET value='1' WHERE key='schema_version'")
    migrated = AtlasMarketDataDatabase(path)
    with migrated.connect() as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(market_events)")}
        version = db.execute(
            "SELECT value FROM market_data_meta WHERE key='schema_version'"
        ).fetchone()[0]
    assert "clock_authority_evidence_id" in columns
    assert version == "2"


def test_event_store_persists_raw_hash_and_clock_evidence_id(tmp_path):
    store = AtlasMarketDataDatabase(tmp_path / "market.sqlite3")
    assert store.insert_event(event()) is True
    with store.connect() as db:
        row = db.execute(
            "SELECT raw_payload_hash,clock_authority_evidence_id "
            "FROM market_events WHERE event_id='evt-1'"
        ).fetchone()
    assert row[0] == "a" * 64
    assert row[1] == "clock-evidence-test-0001"


def test_batch_import_commits_with_exact_readback_receipt(tmp_path):
    store = AtlasMarketDataDatabase(tmp_path / "market.sqlite3")
    payload = {"batch": "test"}
    import hashlib

    digest = hashlib.sha256(b"batch-bytes").hexdigest()
    store.begin_batch("batch-0001", "vps-edge", digest, 11, 1, payload)

    receipt = store.import_events("batch-0001", [event()], digest, 11)

    assert receipt["status"] == "IMPORTED"
    assert receipt["imported_event_count"] == 1
    assert receipt["sha256"] == digest
    with store.connect() as db:
        assert (
            db.execute(
                "SELECT status FROM ingestion_batches WHERE batch_id='batch-0001'"
            ).fetchone()[0]
            == "IMPORTED"
        )
        assert (
            db.execute(
                "SELECT COUNT(*) FROM transfer_receipts WHERE batch_id='batch-0001'"
            ).fetchone()[0]
            == 1
        )
        lineage = db.execute(
            "SELECT raw_payload_hash,clock_authority_evidence_id "
            "FROM market_events WHERE event_id='evt-1'"
        ).fetchone()
        assert tuple(lineage) == ("a" * 64, "clock-evidence-test-0001")


def test_conflicting_batch_event_rolls_back_atomically(tmp_path):
    store = AtlasMarketDataDatabase(tmp_path / "market.sqlite3")
    store.insert_event(event("evt-existing"))
    import hashlib

    digest = hashlib.sha256(b"batch-bytes").hexdigest()
    store.begin_batch("batch-0002", "vps-edge", digest, 11, 1, {"batch": "test"})

    with pytest.raises(MarketDataConflictError):
        store.import_events("batch-0002", [event("evt-existing", close="999")], digest, 11)

    with store.connect() as db:
        assert (
            db.execute(
                "SELECT status FROM ingestion_batches WHERE batch_id='batch-0002'"
            ).fetchone()[0]
            == "VALIDATED"
        )
        assert (
            db.execute(
                "SELECT COUNT(*) FROM transfer_receipts WHERE batch_id='batch-0002'"
            ).fetchone()[0]
            == 0
        )


def test_new_batch_rejects_identical_event_ids_already_in_canonical_store(tmp_path):
    store = AtlasMarketDataDatabase(tmp_path / "market.sqlite3")
    store.insert_event(event("evt-already-present"))
    import hashlib

    digest = hashlib.sha256(b"new-batch-with-old-event").hexdigest()
    store.begin_batch("batch-duplicate-0001", "vps-edge", digest, 24, 1, {"batch": "duplicate"})

    with pytest.raises(MarketDataConflictError, match="already present"):
        store.import_events("batch-duplicate-0001", [event("evt-already-present")], digest, 24)

    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM market_events").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM transfer_receipts").fetchone()[0] == 0
        assert (
            db.execute(
                "SELECT status FROM ingestion_batches WHERE batch_id='batch-duplicate-0001'"
            ).fetchone()[0]
            == "VALIDATED"
        )


def test_batch_rejects_duplicate_event_ids_within_same_payload(tmp_path):
    store = AtlasMarketDataDatabase(tmp_path / "market.sqlite3")
    import hashlib

    digest = hashlib.sha256(b"duplicate-rows-in-batch").hexdigest()
    store.begin_batch("batch-duplicate-0002", "vps-edge", digest, 24, 2, {"batch": "duplicate"})

    with pytest.raises(MarketDataConflictError, match="duplicate event IDs"):
        store.import_events(
            "batch-duplicate-0002", [event("evt-repeat"), event("evt-repeat")], digest, 24
        )

    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM market_events").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM transfer_receipts").fetchone()[0] == 0
