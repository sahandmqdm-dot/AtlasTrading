import hashlib
import json
import sqlite3
import threading
import time
from datetime import UTC, datetime

from atlas_edge.clock import ClockAuthority, ClockSample
from atlas_edge.domain import EventKind, MarketEvent, MarketType
from atlas_edge.quality import validate_event
from atlas_edge.storage import EventStore


def trusted_clock_sample(now: datetime) -> ClockSample:
    evidence = {
        "schema": "atlas.clock-authority.evidence.v1",
        "captured_at_utc": now.isoformat(timespec="milliseconds"),
        "clock_source": "chrony",
        "trusted": True,
        "stratum": 2,
        "leap_status": "Normal",
        "reference_id": "192.0.2.1",
        "system_time": "0.000001 seconds fast",
        "last_offset": "+0.000001 seconds",
        "rms_offset": "0.000002 seconds",
        "root_delay": "0.001 seconds",
        "root_dispersion": "0.002 seconds",
        "selected_source": "^* 192.0.2.1 2 6 377 12 +1us[+2us] +/- 2ms",
        "tracking_output_sha256": "a" * 64,
        "sources_output_sha256": "b" * 64,
        "tracking_error": None,
        "sources_error": None,
    }
    canonical = json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    evidence_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return ClockSample(
        utc=now.isoformat(timespec="milliseconds"),
        monotonic_ns=123456789,
        source="chrony",
        trusted=True,
        evidence_id=evidence_id,
        evidence=evidence,
    )


def make_event(*, raw_payload=True, sample=None):
    now = datetime.now(UTC)
    ts_ms = int(now.timestamp() * 1000)
    return MarketEvent.create(
        "nobitex",
        "BTCUSDT",
        MarketType.MARGIN,
        EventKind.TRADE,
        {"price": "100", "volume_base": "0.1"},
        ts_ms,
        source="nobitex.public.trades.v1",
        observed_at=now.isoformat(),
        available_at=now.isoformat(),
        received_at=now.isoformat(),
        raw_payload={"id": "raw-1", "price": "100.0", "volume": "0.10"} if raw_payload else None,
        clock_sample=sample or trusted_clock_sample(now),
    )


def test_raw_payload_hash_is_over_original_provider_payload():
    event = make_event()
    raw = {"id": "raw-1", "price": "100.0", "volume": "0.10"}
    canonical = json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert event.raw_payload_hash == hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_valid_hash_and_trusted_clock_evidence_allow_pit():
    event = make_event()
    result = validate_event(event, now=datetime.now(UTC))
    assert result.accepted is True
    assert result.pit_eligible is True
    assert result.pit_reasons == ()


def test_missing_raw_hash_keeps_monitoring_event_but_blocks_pit():
    event = make_event(raw_payload=False)
    result = validate_event(event, now=datetime.now(UTC))
    assert result.accepted is True
    assert result.pit_eligible is False
    assert "MISSING_OR_INVALID_RAW_PAYLOAD_HASH" in result.pit_reasons


def test_untrusted_clock_evidence_keeps_monitoring_event_but_blocks_pit():
    now = datetime.now(UTC)
    untrusted = ClockSample(
        utc=now.isoformat(),
        monotonic_ns=9,
        source="system_clock",
        trusted=False,
        evidence_id="0" * 64,
        evidence={
            "schema": "atlas.clock-authority.evidence.v1",
            "captured_at_utc": now.isoformat(),
            "clock_source": "system_clock",
            "trusted": False,
            "stratum": None,
            "leap_status": None,
            "selected_source": None,
        },
    )
    event = make_event(sample=untrusted)
    result = validate_event(event, now=datetime.now(UTC))
    assert result.accepted is True
    assert result.pit_eligible is False
    assert "CLOCK_AUTHORITY_UNTRUSTED" in result.pit_reasons


def test_clock_evidence_id_tampering_blocks_pit():
    from dataclasses import replace

    event = make_event()
    tampered = replace(event, clock_authority_evidence_id="f" * 64)
    result = validate_event(tampered, now=datetime.now(UTC))
    assert result.accepted is True
    assert result.pit_eligible is False
    assert "CLOCK_AUTHORITY_EVIDENCE_ID_MISMATCH" in result.pit_reasons


def test_event_store_persists_monitoring_event_and_pit_blocker(tmp_path):
    store = EventStore(tmp_path / "events.sqlite3")
    event = make_event(raw_payload=False)
    result = store.append_many([event])[0]
    assert result["accepted"] is True
    assert result["pit_eligible"] is False
    with store.connect() as connection:
        row = connection.execute(
            "SELECT raw_payload_hash,clock_authority_evidence_id "
            "FROM market_events WHERE event_id=?",
            (event.event_id,),
        ).fetchone()
        assert row["raw_payload_hash"] is None
        assert row["clock_authority_evidence_id"] == event.clock_authority_evidence_id
        issue = connection.execute(
            "SELECT severity FROM quality_issues "
            "WHERE event_id=? AND code='MISSING_OR_INVALID_RAW_PAYLOAD_HASH'",
            (event.event_id,),
        ).fetchone()
        assert issue["severity"] == "BLOCKER"


def test_legacy_event_store_gets_additive_lineage_columns(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    connection = sqlite3.connect(path)
    connection.execute(
        """CREATE TABLE market_events(
            event_id TEXT PRIMARY KEY, venue TEXT NOT NULL, symbol TEXT NOT NULL,
            market_type TEXT NOT NULL, kind TEXT NOT NULL, exchange_ts_ms INTEGER,
            received_at TEXT NOT NULL, available_at TEXT NOT NULL, observed_at TEXT NOT NULL,
            source TEXT NOT NULL, payload_json TEXT NOT NULL, schema_version INTEGER NOT NULL,
            sequence TEXT, snapshot_id TEXT, is_backfill INTEGER NOT NULL,
            inserted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    connection.commit()
    connection.close()

    store = EventStore(path)
    assert store.schema_check() == "ok"
    with store.connect() as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(market_events)")}
    assert {"raw_payload_hash", "clock_authority_evidence_id"} <= columns


def test_clock_authority_sample_does_not_block_on_chrony_probe(monkeypatch):
    authority_type = ClockAuthority
    entered = threading.Event()
    release = threading.Event()

    def slow_refresh(cls):
        entered.set()
        release.wait(timeout=2)
        return cls._fallback_evidence()

    with authority_type._cache_lock:
        authority_type._cache_evidence = None
        authority_type._cache_evidence_id = None
        authority_type._cache_checked_at = 0.0
        authority_type._refreshing = False
    monkeypatch.setattr(authority_type, "_refresh_evidence", classmethod(slow_refresh))

    started = time.perf_counter()
    sample = authority_type().sample()
    elapsed = time.perf_counter() - started
    assert elapsed < 0.2
    assert sample.trusted is False
    assert entered.wait(timeout=1)

    release.set()
    for _ in range(100):
        with authority_type._cache_lock:
            if not authority_type._refreshing:
                break
        time.sleep(0.01)
    with authority_type._cache_lock:
        authority_type._cache_evidence = None
        authority_type._cache_evidence_id = None
        authority_type._cache_checked_at = 0.0
        authority_type._refreshing = False
