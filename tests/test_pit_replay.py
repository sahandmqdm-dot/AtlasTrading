import hashlib
import json
import sqlite3
from dataclasses import replace
from datetime import timedelta

import pytest
from test_trading_system import candles

from atlas.backtesting.pit_replay import PITReplayError, run_pit_replay
from atlas.research.ohlcv_store import OHLCVDatasetStore


def populated_store(tmp_path):
    rows = candles("up", 60)
    store = OHLCVDatasetStore(tmp_path / "pit.sqlite3")
    enriched = []
    for index, candle in enumerate(rows):
        received = candle.timestamp + timedelta(seconds=40)
        raw_payload = json.dumps(
            {
                "timestamp": candle.timestamp.isoformat(),
                "open": str(candle.open),
                "high": str(candle.high),
                "low": str(candle.low),
                "close": str(candle.close),
                "volume": str(candle.volume),
            },
            sort_keys=True,
        ).encode("utf-8")
        enriched.append(
            replace(
                candle,
                source_event_id=f"{candle.source}:row:{index}",
                observed_at=candle.timestamp,
                received_at=received,
                timestamp_precision="ms",
                raw_payload_hash=hashlib.sha256(raw_payload).hexdigest(),
                raw_payload=raw_payload,
                source_endpoint="/test/candles",
            )
        )
    store.add_candles(enriched)
    for candle in enriched:
        store.record_candle_evidence(
            candle.symbol,
            candle.timeframe,
            candle.timestamp,
            available_at=candle.timestamp + timedelta(seconds=20),
            source_timestamp_kind="source_row_timestamp",
            source_event_id_kind="DERIVED_ROW_KEY",
        )
    return store, enriched


def test_pit_replay_requires_complete_evidence_and_returns_audit(tmp_path):
    store, rows = populated_store(tmp_path)
    result = run_pit_replay(
        store,
        rows[0].symbol,
        rows[0].timeframe,
        as_of=rows[-1].timestamp + timedelta(minutes=1),
    )
    assert result.audit.gate_passed is True
    assert result.audit.certification_status == (
        "NOT_CERTIFIED_PROVIDER_COVERAGE_AND_INDEPENDENT_AUDIT_PENDING"
    )
    assert result.audit.candle_count == 60
    assert result.audit.evidence_count == 60
    assert result.audit.mode == "PIT_GATED_RESEARCH"
    assert result.result.total_candles == 60


def test_pit_replay_rejects_receipt_after_as_of(tmp_path):
    store, rows = populated_store(tmp_path)
    with pytest.raises(PITReplayError, match="after as_of"):
        run_pit_replay(
            store,
            rows[0].symbol,
            rows[0].timeframe,
            as_of=rows[-1].timestamp - timedelta(minutes=1),
        )


def test_pit_replay_rejects_missing_legacy_evidence(tmp_path):
    rows = candles("up", 60)
    store = OHLCVDatasetStore(tmp_path / "legacy.sqlite3")
    store.add_candles(rows)
    with pytest.raises(PITReplayError, match="not recorded"):
        run_pit_replay(
            store,
            rows[0].symbol,
            rows[0].timeframe,
            as_of=rows[-1].timestamp + timedelta(days=1),
        )


def test_pit_replay_rejects_ambiguous_source_timestamp_kind(tmp_path):
    store, rows = populated_store(tmp_path)
    first = rows[0]
    with sqlite3.connect(store.path) as db:
        db.execute(
            "UPDATE candle_evidence SET source_timestamp_kind='response_time' "
            "WHERE symbol=? AND timeframe=? AND timestamp=?",
            (first.symbol, first.timeframe, first.timestamp.isoformat()),
        )
    with pytest.raises(PITReplayError, match="timestamp kind"):
        run_pit_replay(
            store,
            first.symbol,
            first.timeframe,
            as_of=rows[-1].timestamp + timedelta(minutes=1),
        )


def test_pit_replay_rejects_invalid_event_id_kind(tmp_path):
    store, rows = populated_store(tmp_path)
    with pytest.raises(ValueError, match="not PIT-certifiable"):
        store.record_candle_evidence(
            rows[0].symbol,
            rows[0].timeframe,
            rows[0].timestamp,
            available_at=rows[0].timestamp + timedelta(seconds=20),
            source_timestamp_kind="source_row_timestamp",
            source_event_id_kind="UNKNOWN",
        )


def test_pit_replay_rejects_missing_raw_payload_archive(tmp_path):
    store, rows = populated_store(tmp_path)
    with sqlite3.connect(store.path) as db:
        db.execute("DELETE FROM raw_payload_archive")
    with pytest.raises(PITReplayError, match="not archived"):
        run_pit_replay(
            store,
            rows[0].symbol,
            rows[0].timeframe,
            as_of=rows[-1].timestamp + timedelta(minutes=1),
        )


def test_pit_replay_rejects_payload_hash_mismatch(tmp_path):
    store, rows = populated_store(tmp_path)
    with sqlite3.connect(store.path) as db:
        db.execute(
            "UPDATE raw_payload_archive SET payload=? WHERE sha256=?",
            (b"tampered", rows[0].raw_payload_hash),
        )
    with pytest.raises(PITReplayError, match="hash mismatch"):
        run_pit_replay(
            store,
            rows[0].symbol,
            rows[0].timeframe,
            as_of=rows[-1].timestamp + timedelta(minutes=1),
        )


def test_pit_replay_rejects_payload_that_does_not_match_candle(tmp_path):
    store, rows = populated_store(tmp_path)
    forged = json.dumps(
        {
            "timestamp": rows[0].timestamp.isoformat(),
            "open": "999",
            "high": "1000",
            "low": "998",
            "close": "999",
            "volume": "1",
        },
        sort_keys=True,
    ).encode("utf-8")
    forged_hash = hashlib.sha256(forged).hexdigest()
    with sqlite3.connect(store.path) as db:
        db.execute(
            "UPDATE raw_payload_archive SET payload=?, sha256=?, byte_length=? WHERE sha256=?",
            (forged, forged_hash, len(forged), rows[0].raw_payload_hash),
        )
        db.execute(
            "UPDATE candle_evidence SET raw_payload_hash=? WHERE timestamp=?",
            (forged_hash, rows[0].timestamp.isoformat()),
        )
    with pytest.raises(PITReplayError, match="does not contain matching"):
        run_pit_replay(
            store,
            rows[0].symbol,
            rows[0].timeframe,
            as_of=rows[-1].timestamp + timedelta(minutes=1),
        )
