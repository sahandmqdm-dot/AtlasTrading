import hashlib
import json
import sqlite3
from datetime import datetime

import pytest
from deploy import export_nobitex_margin6_incremental as transfer


def _ts(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _event(event_id, received_at, observed_at=None):
    observed_at = observed_at or received_at
    ms = int(_ts(received_at).timestamp() * 1000)
    raw_payload = {"event": event_id, "provider": "nobitex"}
    raw_canonical = json.dumps(
        raw_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    raw_hash = hashlib.sha256(raw_canonical.encode("utf-8")).hexdigest()
    evidence = {
        "schema": "atlas.clock-authority.evidence.v1",
        "captured_at_utc": received_at,
        "clock_source": "chrony",
        "trusted": True,
        "stratum": 2,
        "leap_status": "Normal",
        "selected_source": "^* 192.0.2.1",
        "tracking_output_sha256": "a" * 64,
        "sources_output_sha256": "b" * 64,
    }
    evidence_canonical = json.dumps(
        evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    evidence_id = hashlib.sha256(evidence_canonical.encode("utf-8")).hexdigest()
    payload_json = json.dumps(
        {
            "event": event_id,
            "_clock_authority_evidence": evidence,
            "_timestamp_metadata": {
                "clock_authority_evidence_id": evidence_id,
                "clock_authority_trusted": True,
                "clock_authority_source": "chrony",
                "clock_authority_monotonic_ns": 123,
            },
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return (
        event_id,
        "nobitex",
        "BTCUSDT",
        "MARGIN",
        "ORDERBOOK",
        ms,
        received_at,
        received_at,
        observed_at,
        "nobitex_margin_collector",
        payload_json,
        "v1",
        1,
        "snapshot-" + event_id,
        0,
        raw_hash,
        evidence_id,
        received_at,
    )


def _source(path):
    c = sqlite3.connect(path)
    c.execute("""CREATE TABLE market_events(
        event_id TEXT PRIMARY KEY, venue TEXT NOT NULL, symbol TEXT NOT NULL,
        market_type TEXT NOT NULL, kind TEXT NOT NULL, exchange_ts_ms INTEGER,
        received_at TEXT NOT NULL, available_at TEXT NOT NULL, observed_at TEXT NOT NULL,
        source TEXT NOT NULL, payload_json TEXT NOT NULL, schema_version TEXT NOT NULL,
        sequence INTEGER, snapshot_id TEXT, is_backfill INTEGER NOT NULL,
        raw_payload_hash TEXT, clock_authority_evidence_id TEXT,
        inserted_at TEXT NOT NULL
    )""")
    c.execute(
        "CREATE INDEX ix_events_market_time ON market_events(venue,symbol,kind,exchange_ts_ms)"
    )
    c.executemany(
        "INSERT INTO market_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            _event("new", "2026-12-30T10:00:10+00:00", "2026-12-30T10:00:00+00:00"),
            _event("late-within-overlap", "2026-12-29T11:00:00+00:00", "2026-12-29T10:59:50+00:00"),
            _event("already-acked", "2026-12-30T10:00:20+00:00", "2026-12-30T10:00:10+00:00"),
            _event("too-old", "2026-12-29T09:59:59+00:00", "2026-12-29T09:59:50+00:00"),
        ],
    )
    c.commit()
    c.close()


def _ack_state(path):
    c = sqlite3.connect(path)
    c.execute(
        "CREATE TABLE acked_event_ids(event_id TEXT PRIMARY KEY,batch_id TEXT,acknowledged_at TEXT)"
    )
    c.execute(
        "INSERT INTO acked_event_ids VALUES('already-acked','prior','2026-12-30T09:00:00+00:00')"
    )
    c.commit()
    c.close()


def _cutoffs():
    return {
        f"{s}|{k}": "2026-12-30T10:00:00+00:00" for s in transfer.SYMBOLS for k in transfer.KINDS
    }


def test_export_uses_24h_overlap_and_ack_ledger_and_never_mutates_source(tmp_path):
    source, state, snapshot = (
        tmp_path / "source.sqlite3",
        tmp_path / "ack.sqlite3",
        tmp_path / "batch.sqlite3",
    )
    _source(source)
    _ack_state(state)
    result = transfer.export_snapshot(source, _cutoffs(), snapshot, state, 5000)
    assert result["event_count"] == 2
    assert result["selection_mode"] == "24H_OVERLAP_PLUS_UNACKNOWLEDGED_EVENT_ID_LEDGER"
    out = sqlite3.connect(snapshot)
    ids = {r[0] for r in out.execute("SELECT event_id FROM market_events")}
    out.close()
    assert ids == {"new", "late-within-overlap"}
    src = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    assert src.execute("SELECT COUNT(*) FROM market_events").fetchone()[0] == 4
    src.close()


def test_ack_recording_is_idempotent(tmp_path):
    source, state, snapshot = (
        tmp_path / "source.sqlite3",
        tmp_path / "ack.sqlite3",
        tmp_path / "batch.sqlite3",
    )
    _source(source)
    _ack_state(state)
    transfer.export_snapshot(source, _cutoffs(), snapshot, state, 5000)
    manifest = {
        "batch_id": "batch-test",
        "event_count": 2,
        "sha256": "a" * 64,
        "byte_count": snapshot.stat().st_size,
        "readback_hash": "b" * 64,
    }
    ack = {"acknowledged_at": "2026-12-30T10:01:00+00:00"}
    assert transfer.record_acknowledged_events(snapshot, state, manifest, ack) == 2
    assert transfer.record_acknowledged_events(snapshot, state, manifest, ack) == 2
    c = sqlite3.connect(state)
    assert c.execute("SELECT COUNT(*) FROM acked_event_ids").fetchone()[0] == 3
    assert c.execute("SELECT COUNT(*) FROM transfer_batches").fetchone()[0] == 1
    c.close()


def test_no_new_events_returns_none_and_removes_empty_snapshot(tmp_path):
    source, state, snapshot = (
        tmp_path / "source.sqlite3",
        tmp_path / "ack.sqlite3",
        tmp_path / "empty.sqlite3",
    )
    _source(source)
    _ack_state(state)
    future = {
        f"{s}|{k}": "2035-01-01T00:00:00+00:00" for s in transfer.SYMBOLS for k in transfer.KINDS
    }
    assert transfer.export_snapshot(source, future, snapshot, state, 5000) is None
    assert not snapshot.exists()


def test_ack_validation_fails_closed_on_hash_mismatch():
    manifest = {
        "batch_id": "batch-test",
        "sha256": "a" * 64,
        "byte_count": 100,
        "event_count": 2,
        "readback_hash": "b" * 64,
    }
    ack = {
        "status": "IMPORTED",
        "batch_id": "batch-test",
        "sha256": "c" * 64,
        "byte_count": 100,
        "imported_event_count": 2,
        "readback_hash": "b" * 64,
        "acknowledged_at": "2026-12-30T10:01:00+00:00",
    }
    with pytest.raises(RuntimeError, match="ack_mismatch:sha256"):
        transfer.validate_ack(ack, manifest)


def test_pending_ack_recovery_advances_cursor_after_validating_receipt(tmp_path):
    source, state, snapshot = (
        tmp_path / "source.sqlite3",
        tmp_path / "ack.sqlite3",
        tmp_path / "batch.sqlite3",
    )
    _source(source)
    _ack_state(state)
    result = transfer.export_snapshot(source, _cutoffs(), snapshot, state, 5000)
    out = tmp_path / "out"
    out.mkdir()
    batch_id = "batch-test-123"
    snapshot_path = out / (batch_id + ".sqlite3")
    snapshot.replace(snapshot_path)
    manifest = {
        "batch_id": batch_id,
        "event_count": result["event_count"],
        "sha256": result["sha256"],
        "byte_count": result["byte_count"],
        "readback_hash": result["readback_hash"],
        "max_received_at_by_symbol_kind": {"BTCUSDT|ORDERBOOK": "2026-12-30T10:00:10+00:00"},
    }
    mp = out / (batch_id + ".manifest.json")
    transfer.atomic_json(mp, {**manifest, "status": "SNAPSHOT_READY"})
    ack = {
        "status": "IMPORTED",
        "batch_id": batch_id,
        "sha256": result["sha256"],
        "byte_count": result["byte_count"],
        "imported_event_count": result["event_count"],
        "readback_hash": result["readback_hash"],
        "acknowledged_at": "2026-12-30T10:01:00+00:00",
    }
    transfer.atomic_json(out / (batch_id + ".ack.json"), ack)
    cursor_path = tmp_path / "cursor.json"
    transfer.atomic_json(
        cursor_path, {"schema": "atlas.nobitex.margin6.cursor.v1", "cutoffs": _cutoffs()}
    )
    saved = transfer.pending_batches(out)
    assert len(saved) == 1
    transfer.finish_pending(
        mp, saved[0][1], cursor_path, state, "http://100.75.247.95:8790/v2/events"
    )
    final = json.loads(mp.read_text())
    assert final["status"] == "IMPORTED"
    updated = json.loads(cursor_path.read_text())
    assert updated["cutoffs"]["BTCUSDT|ORDERBOOK"] == "2026-12-30T10:00:10+00:00"
