import hashlib
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from deploy.export_nobitex_margin6_incremental import (
    KINDS,
    SYMBOLS,
    export_snapshot,
)


def create_source(path: Path, *, valid_lineage: bool, stale_evidence: bool = False):
    connection = sqlite3.connect(path)
    connection.execute(
        """CREATE TABLE market_events(
            event_id TEXT PRIMARY KEY, venue TEXT NOT NULL, symbol TEXT NOT NULL,
            market_type TEXT NOT NULL, kind TEXT NOT NULL, exchange_ts_ms INTEGER,
            received_at TEXT NOT NULL, available_at TEXT NOT NULL, observed_at TEXT NOT NULL,
            source TEXT NOT NULL, payload_json TEXT NOT NULL, schema_version INTEGER NOT NULL,
            sequence TEXT, snapshot_id TEXT, is_backfill INTEGER NOT NULL,
            raw_payload_hash TEXT, clock_authority_evidence_id TEXT
        )"""
    )
    connection.execute(
        "CREATE INDEX ix_events_market_time ON market_events(venue,symbol,kind,exchange_ts_ms)"
    )
    now = datetime.now(UTC)
    ts = int(now.timestamp() * 1000)
    evidence = {
        "schema": "atlas.clock-authority.evidence.v1",
        "captured_at_utc": (now - timedelta(minutes=5) if stale_evidence else now).isoformat(
            timespec="milliseconds"
        ),
        "clock_source": "chrony",
        "trusted": True,
        "stratum": 2,
        "leap_status": "Normal",
        "selected_source": "^* 192.0.2.1",
        "tracking_output_sha256": "a" * 64,
        "sources_output_sha256": "b" * 64,
    }
    canonical = json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    evidence_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    payload = json.dumps(
        {
            "trade_id": "t1",
            "_clock_authority_evidence": evidence,
            "_timestamp_metadata": {
                "clock_authority_evidence_id": evidence_id,
                "clock_authority_trusted": True,
                "clock_authority_source": "chrony",
                "clock_authority_monotonic_ns": 123,
            },
        }
    )
    connection.execute(
        """INSERT INTO market_events(
            event_id,venue,symbol,market_type,kind,exchange_ts_ms,received_at,
            available_at,observed_at,source,payload_json,schema_version,sequence,
            snapshot_id,is_backfill,raw_payload_hash,clock_authority_evidence_id
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            "evt-1",
            "nobitex",
            "BTCUSDT",
            "MARGIN",
            "TRADE",
            ts,
            now.isoformat(),
            now.isoformat(),
            now.isoformat(),
            "nobitex.public.trades.v1",
            payload,
            1,
            "t1",
            None,
            0,
            "a" * 64 if valid_lineage else None,
            evidence_id if valid_lineage else None,
        ),
    )
    connection.commit()
    connection.close()

    ack = sqlite3.connect(path.parent / "ack.sqlite3")
    ack.execute("CREATE TABLE acked_event_ids(event_id TEXT PRIMARY KEY)")
    ack.commit()
    ack.close()
    cutoffs = {
        f"{symbol}|{kind}": (now + timedelta(minutes=1)).isoformat()
        for symbol in SYMBOLS
        for kind in KINDS
    }
    return cutoffs, path.parent / "ack.sqlite3"


def test_export_requires_both_lineage_fields(tmp_path):
    source = tmp_path / "source.sqlite3"
    cutoffs, ack = create_source(source, valid_lineage=False)
    with pytest.raises(RuntimeError, match="raw_payload_hash_missing_or_invalid"):
        export_snapshot(source, cutoffs, tmp_path / "snapshot.sqlite3", ack, 100)


def test_export_manifest_counts_verified_lineage_rows(tmp_path):
    source = tmp_path / "source.sqlite3"
    cutoffs, ack = create_source(source, valid_lineage=True)
    manifest = export_snapshot(source, cutoffs, tmp_path / "snapshot.sqlite3", ack, 100)
    assert manifest is not None
    assert manifest["event_count"] == 1
    assert manifest["raw_payload_hash_rows"] == 1
    assert manifest["clock_authority_evidence_rows"] == 1
    assert manifest["clock_authority_evidence_column_present"] is True


def test_export_rejects_stale_clock_evidence(tmp_path):
    source = tmp_path / "source.sqlite3"
    cutoffs, ack = create_source(source, valid_lineage=True, stale_evidence=True)
    with pytest.raises(RuntimeError, match="clock_authority_evidence_stale"):
        export_snapshot(source, cutoffs, tmp_path / "snapshot.sqlite3", ack, 100)
