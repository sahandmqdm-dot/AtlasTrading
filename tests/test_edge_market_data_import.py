from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from atlas.market_data.database import AtlasMarketDataDatabase
from atlas.market_data.edge_import import EdgeImportError, import_edge_sqlite_batch


def make_snapshot(path, payload=None, include_raw_hash=False, raw_hash=None):
    db = sqlite3.connect(path)
    raw_column = ", raw_payload_hash TEXT" if include_raw_hash else ""
    db.execute(f"""CREATE TABLE market_events(
        event_id TEXT PRIMARY KEY, venue TEXT NOT NULL, symbol TEXT NOT NULL,
        market_type TEXT NOT NULL, kind TEXT NOT NULL, exchange_ts_ms INTEGER,
        received_at TEXT NOT NULL, available_at TEXT NOT NULL, observed_at TEXT NOT NULL,
        source TEXT NOT NULL, payload_json TEXT NOT NULL, schema_version INTEGER NOT NULL,
        sequence TEXT, snapshot_id TEXT, is_backfill INTEGER NOT NULL{raw_column},
        inserted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    if include_raw_hash:
        db.execute(
            """INSERT INTO market_events(
            event_id,venue,symbol,market_type,kind,exchange_ts_ms,received_at,
            available_at,observed_at,source,payload_json,schema_version,sequence,
            snapshot_id,is_backfill,raw_payload_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "edge-evt-1",
                "bitget",
                "BTCUSDT",
                "PERPETUAL",
                "ticker",
                1797800000000,
                "2026-12-20T18:00:00+00:00",
                "2026-12-20T18:00:00.010+00:00",
                "2026-12-20T18:00:00.005+00:00",
                "public_ws",
                json.dumps(payload or {"last": "100.5"}),
                1,
                "12",
                "snap-1",
                0,
                raw_hash,
            ),
        )
    else:
        db.execute(
            """INSERT INTO market_events(
            event_id,venue,symbol,market_type,kind,exchange_ts_ms,received_at,
            available_at,observed_at,source,payload_json,schema_version,sequence,
            snapshot_id,is_backfill) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "edge-evt-1",
                "bitget",
                "BTCUSDT",
                "PERPETUAL",
                "ticker",
                1797800000000,
                "2026-12-20T18:00:00+00:00",
                "2026-12-20T18:00:00.010+00:00",
                "2026-12-20T18:00:00.005+00:00",
                "public_ws",
                json.dumps(payload or {"last": "100.5"}),
                1,
                "12",
                "snap-1",
                0,
            ),
        )
    db.commit()
    db.close()


def identity(path):
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_size


def test_edge_snapshot_import_is_atomic_and_replayable(tmp_path):
    source = tmp_path / "edge.sqlite3"
    make_snapshot(source)
    digest, size = identity(source)
    store = AtlasMarketDataDatabase(tmp_path / "atlas.sqlite3")

    first = import_edge_sqlite_batch(
        source,
        batch_id="edge-batch-0001",
        source_node="vps-edge",
        expected_sha256=digest,
        expected_byte_count=size,
        store=store,
    )
    second = import_edge_sqlite_batch(
        source,
        batch_id="edge-batch-0001",
        source_node="vps-edge",
        expected_sha256=digest,
        expected_byte_count=size,
        store=store,
    )

    assert first["status"] == "IMPORTED"
    assert first["imported_event_count"] == 1
    assert second["status"] == "IMPORTED"
    assert second["readback_hash"] == first["readback_hash"]
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM market_events").fetchone()[0] == 1
        assert (
            db.execute(
                "SELECT status FROM ingestion_batches WHERE batch_id='edge-batch-0001'"
            ).fetchone()[0]
            == "IMPORTED"
        )


def test_edge_snapshot_rejects_hash_mismatch_before_import(tmp_path):
    source = tmp_path / "edge.sqlite3"
    make_snapshot(source)
    store = AtlasMarketDataDatabase(tmp_path / "atlas.sqlite3")

    with pytest.raises(EdgeImportError, match="sha256_mismatch"):
        import_edge_sqlite_batch(
            source,
            batch_id="edge-batch-0002",
            source_node="vps-edge",
            expected_sha256="0" * 64,
            expected_byte_count=source.stat().st_size,
            store=store,
        )

    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM ingestion_batches").fetchone()[0] == 0


def test_edge_snapshot_conflict_leaves_batch_validated(tmp_path):
    source = tmp_path / "edge.sqlite3"
    make_snapshot(source, {"last": "999"})
    digest, size = identity(source)
    store = AtlasMarketDataDatabase(tmp_path / "atlas.sqlite3")
    store.insert_event(
        {
            "event_id": "edge-evt-1",
            "venue": "bitget",
            "symbol": "BTCUSDT",
            "market_type": "PERPETUAL",
            "kind": "ticker",
            "received_at": "2026-12-20T18:00:00+00:00",
            "available_at": "2026-12-20T18:00:00.010+00:00",
            "observed_at": "2026-12-20T18:00:00.005+00:00",
            "source": "public_ws",
            "payload": {"last": "100.5"},
            "schema_version": 1,
        }
    )

    with pytest.raises(ValueError):
        import_edge_sqlite_batch(
            source,
            batch_id="edge-batch-0003",
            source_node="vps-edge",
            expected_sha256=digest,
            expected_byte_count=size,
            store=store,
        )

    with store.connect() as db:
        assert (
            db.execute(
                "SELECT status FROM ingestion_batches WHERE batch_id='edge-batch-0003'"
            ).fetchone()[0]
            == "VALIDATED"
        )
        assert db.execute("SELECT COUNT(*) FROM transfer_receipts").fetchone()[0] == 0


def test_edge_snapshot_preserves_optional_raw_payload_hash(tmp_path):
    source = tmp_path / "edge-with-raw-hash.sqlite3"
    raw_hash = "a" * 64
    make_snapshot(source, include_raw_hash=True, raw_hash=raw_hash)
    digest, size = identity(source)
    store = AtlasMarketDataDatabase(tmp_path / "atlas.sqlite3")

    result = import_edge_sqlite_batch(
        source,
        batch_id="edge-batch-raw-hash",
        source_node="vps-edge",
        expected_sha256=digest,
        expected_byte_count=size,
        store=store,
    )

    assert result["status"] == "IMPORTED"
    with store.connect() as db:
        assert (
            db.execute(
                "SELECT raw_payload_hash FROM market_events WHERE event_id='edge-evt-1'"
            ).fetchone()[0]
            == raw_hash
        )
        manifest = json.loads(
            db.execute(
                "SELECT manifest_json FROM ingestion_batches WHERE batch_id='edge-batch-raw-hash'"
            ).fetchone()[0]
        )
    assert manifest["raw_payload_hash_column_present"] is True
