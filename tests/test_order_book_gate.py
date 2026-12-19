import sqlite3
from datetime import UTC, datetime, timedelta

from atlas.market_data.order_book_gate import evaluate_order_book_pit_gate
from atlas.market_data.order_book_journal import OrderBookJournal


def _snapshot(journal, now):
    journal.invalidate_stream(
        source="bybit",
        instrument="BTCUSDT",
        received_at=now,
        reason="test connection boundary",
    )
    journal.record_snapshot(
        source="bybit",
        instrument="BTCUSDT",
        bids=[["99", "2"]],
        asks=[["101", "3"]],
        observed_at=now - timedelta(milliseconds=100),
        received_at=now - timedelta(milliseconds=50),
        processed_at=now - timedelta(milliseconds=25),
        timestamp_precision="ms",
        source_clock="BYBIT_ORDERBOOK_CTS",
        sequence=100,
        raw_payload={
            "type": "snapshot",
            "data": {"s": "BTCUSDT", "u": 100},
            "cts": int((now - timedelta(milliseconds=100)).timestamp() * 1000),
        },
        as_of=now,
        max_age_seconds=5,
    )
    journal.record_bybit_delta(
        source="bybit",
        instrument="BTCUSDT",
        update_id=101,
        observed_at=now - timedelta(milliseconds=20),
        received_at=now - timedelta(milliseconds=10),
        processed_at=now,
        timestamp_precision="ms",
        raw_payload={
            "type": "delta",
            "data": {"s": "BTCUSDT", "u": 101},
            "cts": int((now - timedelta(milliseconds=20)).timestamp() * 1000),
        },
        reconstruction_accepted=True,
        reconstruction_reason="delta applied",
    )


def _clock_pass():
    return {
        "status": "PASS_FOR_LOCAL_TIMESTAMPING",
        "timestamp_ingestion_allowed": True,
    }


def test_order_book_gate_passes_only_fresh_synchronized_hashed_book(tmp_path):
    path = tmp_path / "book.sqlite3"
    journal = OrderBookJournal(path)
    now = datetime.now(UTC)
    _snapshot(journal, now)

    result = evaluate_order_book_pit_gate(
        path,
        source="bybit",
        instrument="BTCUSDT",
        clock_authority_gate=_clock_pass(),
        now=now,
        max_event_age_seconds=2,
    )
    assert result.pit_eligible is True
    assert result.state == "PASS"
    assert result.last_sequence == 101
    assert result.last_event_kind == "BYBIT_DELTA"
    assert result.journal_hash_valid is True


def test_order_book_gate_blocks_after_collector_stops(tmp_path):
    path = tmp_path / "book.sqlite3"
    journal = OrderBookJournal(path)
    now = datetime.now(UTC)
    _snapshot(journal, now)
    journal.invalidate_stream(
        source="bybit",
        instrument="BTCUSDT",
        received_at=now,
        reason="collector stopped",
    )
    result = evaluate_order_book_pit_gate(
        path,
        source="bybit",
        instrument="BTCUSDT",
        clock_authority_gate=_clock_pass(),
        now=now,
    )
    assert result.pit_eligible is False
    assert result.sequence_state == "WAITING_FOR_SNAPSHOT"


def test_order_book_gate_requires_clock_authority_pass(tmp_path):
    path = tmp_path / "book.sqlite3"
    journal = OrderBookJournal(path)
    now = datetime.now(UTC)
    _snapshot(journal, now)
    result = evaluate_order_book_pit_gate(
        path,
        source="bybit",
        instrument="BTCUSDT",
        clock_authority_gate={"status": "BLOCKED", "timestamp_ingestion_allowed": False},
        now=now,
    )
    assert result.pit_eligible is False
    assert result.journal_hash_valid is True
    assert result.clock_authority_allowed is False


def test_order_book_gate_detects_raw_payload_hash_tampering(tmp_path):
    path = tmp_path / "book.sqlite3"
    journal = OrderBookJournal(path)
    now = datetime.now(UTC)
    _snapshot(journal, now)
    db = sqlite3.connect(path)
    db.execute("DROP TRIGGER order_book_journal_no_update")
    db.execute("UPDATE order_book_events SET raw_payload_json='{}' WHERE event_kind='SNAPSHOT'")
    db.commit()
    db.close()

    result = evaluate_order_book_pit_gate(
        path,
        source="bybit",
        instrument="BTCUSDT",
        clock_authority_gate=_clock_pass(),
        now=now,
    )
    assert result.pit_eligible is False
    assert result.journal_hash_valid is False


def test_order_book_gate_blocks_stale_accepted_event(tmp_path):
    path = tmp_path / "book.sqlite3"
    journal = OrderBookJournal(path)
    now = datetime.now(UTC)
    old = now - timedelta(seconds=10)
    journal.invalidate_stream(
        source="bybit",
        instrument="BTCUSDT",
        received_at=old,
        reason="test connection boundary",
    )
    journal.record_snapshot(
        source="bybit",
        instrument="BTCUSDT",
        bids=[["99", "2"]],
        asks=[["101", "3"]],
        observed_at=old,
        received_at=old,
        processed_at=old,
        timestamp_precision="ms",
        source_clock="BYBIT_ORDERBOOK_CTS",
        sequence=100,
        raw_payload={
            "type": "snapshot",
            "data": {"s": "BTCUSDT", "u": 100},
            "cts": int(old.timestamp() * 1000),
        },
        as_of=old,
        max_age_seconds=20,
    )
    journal.record_bybit_delta(
        source="bybit",
        instrument="BTCUSDT",
        update_id=101,
        observed_at=old,
        received_at=old,
        processed_at=old,
        timestamp_precision="ms",
        raw_payload={
            "type": "delta",
            "data": {"s": "BTCUSDT", "u": 101},
            "cts": int(old.timestamp() * 1000),
        },
        reconstruction_accepted=True,
        reconstruction_reason="delta applied",
    )
    result = evaluate_order_book_pit_gate(
        path,
        source="bybit",
        instrument="BTCUSDT",
        clock_authority_gate=_clock_pass(),
        now=now,
        max_event_age_seconds=2,
    )
    assert result.pit_eligible is False
    assert "latest accepted order-book event is stale" in result.reasons


def test_order_book_gate_detects_sequence_column_tampering_against_raw_u(tmp_path):
    path = tmp_path / "book.sqlite3"
    journal = OrderBookJournal(path)
    now = datetime.now(UTC)
    _snapshot(journal, now)
    db = sqlite3.connect(path)
    db.execute("DROP TRIGGER order_book_journal_no_update")
    db.execute("UPDATE order_book_events SET sequence=102 WHERE event_kind='BYBIT_DELTA'")
    db.commit()
    db.close()

    result = evaluate_order_book_pit_gate(
        path,
        source="bybit",
        instrument="BTCUSDT",
        clock_authority_gate=_clock_pass(),
        now=now,
    )
    assert result.pit_eligible is False
    assert result.sequence_state == "RESNAPSHOT_REQUIRED"
    assert (
        "order-book journal sequence metadata does not match replayed raw events" in result.reasons
    )


def test_order_book_gate_detects_observed_time_tampering_against_raw_cts(tmp_path):
    path = tmp_path / "book.sqlite3"
    journal = OrderBookJournal(path)
    now = datetime.now(UTC)
    _snapshot(journal, now)
    db = sqlite3.connect(path)
    db.execute("DROP TRIGGER order_book_journal_no_update")
    db.execute(
        "UPDATE order_book_events SET observed_at=? WHERE event_kind='BYBIT_DELTA'",
        (now.isoformat(),),
    )
    db.commit()
    db.close()

    result = evaluate_order_book_pit_gate(
        path,
        source="bybit",
        instrument="BTCUSDT",
        clock_authority_gate=_clock_pass(),
        now=now,
    )
    assert result.pit_eligible is False
    assert "stored event timestamp does not match raw exchange cts" in result.reasons


def test_order_book_gate_replays_duplicate_delta_without_advancing_book(tmp_path):
    path = tmp_path / "book.sqlite3"
    journal = OrderBookJournal(path)
    now = datetime.now(UTC)
    _snapshot(journal, now)
    journal.record_bybit_delta(
        source="bybit",
        instrument="BTCUSDT",
        update_id=101,
        observed_at=now,
        received_at=now,
        processed_at=now,
        timestamp_precision="ms",
        raw_payload={
            "type": "delta",
            "data": {"s": "BTCUSDT", "u": 101},
            "cts": int(now.timestamp() * 1000),
        },
        reconstruction_accepted=True,
        reconstruction_reason="duplicate replay",
    )
    result = evaluate_order_book_pit_gate(
        path,
        source="bybit",
        instrument="BTCUSDT",
        clock_authority_gate=_clock_pass(),
        now=now,
    )
    assert result.pit_eligible is True
    assert result.sequence_state == "SYNCHRONIZED"
    assert result.last_sequence == 101


def test_order_book_gate_replays_sequence_gap_as_blocked(tmp_path):
    path = tmp_path / "book.sqlite3"
    journal = OrderBookJournal(path)
    now = datetime.now(UTC)
    _snapshot(journal, now)
    journal.record_bybit_delta(
        source="bybit",
        instrument="BTCUSDT",
        update_id=103,
        observed_at=now,
        received_at=now,
        processed_at=now,
        timestamp_precision="ms",
        raw_payload={
            "type": "delta",
            "data": {"s": "BTCUSDT", "u": 103},
            "cts": int(now.timestamp() * 1000),
        },
        reconstruction_accepted=False,
        reconstruction_reason="update-ID gap",
    )
    result = evaluate_order_book_pit_gate(
        path,
        source="bybit",
        instrument="BTCUSDT",
        clock_authority_gate=_clock_pass(),
        now=now,
    )
    assert result.pit_eligible is False
    assert result.sequence_state == "RESNAPSHOT_REQUIRED"
