import hashlib
import json
import sqlite3
from datetime import UTC, datetime

import atlas_edge.quality_bridge as bridge
import pytest
from atlas_edge.clock import ClockSample


def _sample(trusted=True):
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    evidence = {
        "schema": "atlas.clock-authority.evidence.v1",
        "captured_at_utc": now,
        "clock_source": "chrony" if trusted else "system_clock",
        "trusted": trusted,
        "stratum": 2 if trusted else None,
        "leap_status": "Normal" if trusted else None,
        "selected_source": "^* 192.0.2.1" if trusted else None,
        "tracking_output_sha256": "a" * 64 if trusted else None,
        "sources_output_sha256": "b" * 64 if trusted else None,
    }
    canonical = json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    evidence_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return ClockSample(now, 123456789, evidence["clock_source"], trusted, evidence_id, evidence)


def _db():
    connection = sqlite3.connect(":memory:")
    connection.execute(
        """CREATE TABLE market_events(
            event_id TEXT PRIMARY KEY, venue TEXT NOT NULL, symbol TEXT NOT NULL,
            market_type TEXT NOT NULL, kind TEXT NOT NULL, exchange_ts_ms INTEGER,
            received_at TEXT NOT NULL, available_at TEXT NOT NULL, observed_at TEXT NOT NULL,
            source TEXT NOT NULL, payload_json TEXT NOT NULL, schema_version INTEGER NOT NULL,
            sequence TEXT, snapshot_id TEXT, is_backfill INTEGER NOT NULL,
            raw_payload_hash TEXT, clock_authority_evidence_id TEXT, inserted_at TEXT NOT NULL
        )"""
    )
    return connection


def test_quality_bridge_writes_verified_payload_and_clock_lineage(monkeypatch):
    sample = _sample()
    monkeypatch.setattr(bridge, "_trusted_clock_sample", lambda: sample)
    connection = _db()
    payload = {"venue": "nobitex", "symbol": "BTCUSDT", "status": "ACTIVE"}

    bridge.event(
        connection, "edge-health-test", "nobitex", "BTCUSDT", "MARGIN",
        "SYMBOL_HEALTH", None, sample.utc, sample.utc, payload,
    )

    row = connection.execute(
        "SELECT raw_payload_hash,clock_authority_evidence_id,payload_json "
        "FROM market_events WHERE event_id='edge-health-test'"
    ).fetchone()
    expected_raw = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                   allow_nan=False).encode("utf-8")
    ).hexdigest()
    assert row[0] == expected_raw
    assert row[1] == sample.evidence_id
    stored = json.loads(row[2])
    assert stored["_clock_authority_evidence"] == sample.evidence
    metadata = stored["_timestamp_metadata"]
    assert metadata["clock_authority_evidence_id"] == sample.evidence_id
    assert metadata["clock_authority_trusted"] is True
    assert metadata["clock_authority_monotonic_ns"] > 0


def test_quality_bridge_fails_closed_without_trusted_clock(monkeypatch):
    sample = _sample(trusted=False)
    monkeypatch.setattr(bridge, "_trusted_clock_sample", lambda: sample)
    connection = _db()

    with pytest.raises(RuntimeError, match="CLOCK_AUTHORITY_NOT_TRUSTED"):
        bridge.event(
            connection, "edge-health-test", "nobitex", "BTCUSDT", "MARGIN",
            "SYMBOL_HEALTH", None, sample.utc, sample.utc, {"status": "ACTIVE"},
        )

    assert connection.execute("SELECT COUNT(*) FROM market_events").fetchone()[0] == 0
