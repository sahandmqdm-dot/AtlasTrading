from datetime import UTC, datetime, timedelta

import pytest

from atlas.market_data.order_book_journal import OrderBookJournal, OrderBookSequenceRecovery


def test_sequence_recovery_requires_snapshot_anchor():
    tracker = OrderBookSequenceRecovery()
    result = tracker.apply_update(previous_sequence=10, sequence=11)
    assert result.state == "WAITING_FOR_SNAPSHOT"
    assert result.accepted is False


def test_sequence_recovery_accepts_contiguous_previous_pointer_chain():
    tracker = OrderBookSequenceRecovery()
    assert tracker.install_snapshot(100).state == "SYNCHRONIZED"
    result = tracker.apply_update(previous_sequence=100, sequence=104)
    assert result.accepted is True
    assert result.last_sequence == 104
    assert tracker.apply_update(previous_sequence=104, sequence=109).accepted is True


def test_sequence_gap_forces_resnapshot_and_blocks_following_diffs():
    tracker = OrderBookSequenceRecovery()
    tracker.install_snapshot(100)
    gap = tracker.apply_update(previous_sequence=99, sequence=105)
    assert gap.state == "RESNAPSHOT_REQUIRED"
    assert gap.accepted is False
    blocked = tracker.apply_update(previous_sequence=105, sequence=106)
    assert blocked.state == "RESNAPSHOT_REQUIRED"
    assert blocked.accepted is False


def test_duplicate_update_is_ignored_without_advancing_sequence():
    tracker = OrderBookSequenceRecovery()
    tracker.install_snapshot(100)
    tracker.apply_update(previous_sequence=100, sequence=101)
    duplicate = tracker.apply_update(previous_sequence=100, sequence=101)
    assert duplicate.accepted is False
    assert duplicate.last_sequence == 101
    assert duplicate.state == "SYNCHRONIZED"


def test_invalid_sequence_regression_requires_snapshot():
    tracker = OrderBookSequenceRecovery()
    tracker.install_snapshot(100)
    result = tracker.apply_update(previous_sequence=100, sequence=99)
    assert result.state == "RESNAPSHOT_REQUIRED"


def test_order_book_journal_records_snapshot_and_diff_chain(tmp_path):
    journal = OrderBookJournal(tmp_path / "book.sqlite3")
    now = datetime.now(UTC)
    snapshot = journal.record_snapshot(
        source="bybit",
        instrument="BTCUSDT",
        bids=[["99", "2"]],
        asks=[["101", "3"]],
        observed_at=now - timedelta(milliseconds=100),
        received_at=now - timedelta(milliseconds=50),
        processed_at=now - timedelta(milliseconds=25),
        timestamp_precision="ms",
        source_clock="BYBIT_ORDERBOOK",
        sequence=100,
        raw_payload={"u": 100, "b": [["99", "2"]], "a": [["101", "3"]]},
        as_of=now,
        max_age_seconds=5,
    )
    assert snapshot["integrity_state"] == "PASS"
    assert snapshot["sequence_state"] == "SYNCHRONIZED"
    update = journal.record_diff(
        source="bybit",
        instrument="BTCUSDT",
        sequence=101,
        previous_sequence=100,
        observed_at=now - timedelta(milliseconds=20),
        received_at=now - timedelta(milliseconds=10),
        processed_at=now,
        timestamp_precision="ms",
        raw_payload={"u": 101, "pu": 100},
    )
    assert update["accepted"] is True
    assert journal.count() == 2
    assert [row["event_kind"] for row in journal.read()] == ["SNAPSHOT", "DIFF"]


def test_order_book_journal_persists_gap_and_requires_resnapshot(tmp_path):
    journal = OrderBookJournal(tmp_path / "book.sqlite3")
    now = datetime.now(UTC)
    journal.record_snapshot(
        source="okx",
        instrument="BTC-USDT-SWAP",
        bids=[["99", "2"]],
        asks=[["101", "3"]],
        observed_at=now - timedelta(milliseconds=100),
        received_at=now - timedelta(milliseconds=50),
        processed_at=now,
        timestamp_precision="ms",
        source_clock="OKX_ORDERBOOK",
        sequence=500,
        raw_payload={"seqId": 500},
        as_of=now,
        max_age_seconds=5,
    )
    result = journal.record_diff(
        source="okx",
        instrument="BTC-USDT-SWAP",
        sequence=505,
        previous_sequence=501,
        observed_at=now,
        received_at=now,
        processed_at=now,
        timestamp_precision="ms",
        raw_payload={"seqId": 505, "prevSeqId": 501},
    )
    assert result["sequence_state"] == "RESNAPSHOT_REQUIRED"
    assert result["accepted"] is False
    assert journal.read()[-1]["integrity_state"] == "NOT_RECONSTRUCTED"


def test_invalid_snapshot_cannot_anchor_sequence(tmp_path):
    journal = OrderBookJournal(tmp_path / "book.sqlite3")
    now = datetime.now(UTC)
    result = journal.record_snapshot(
        source="bitget",
        instrument="BTCUSDT",
        bids=[["102", "2"]],
        asks=[["101", "3"]],
        observed_at=now,
        received_at=now,
        processed_at=now,
        timestamp_precision="ms",
        source_clock="BITGET_ORDERBOOK",
        sequence=10,
        raw_payload={"ts": 1},
        as_of=now,
        max_age_seconds=5,
    )
    assert result["integrity_state"] == "BLOCKED"
    assert result["sequence_state"] == "WAITING_FOR_SNAPSHOT"


def test_order_book_journal_is_append_only(tmp_path):
    journal = OrderBookJournal(tmp_path / "book.sqlite3")
    now = datetime.now(UTC)
    journal.record_diff(
        source="bybit",
        instrument="BTCUSDT",
        sequence=1,
        previous_sequence=0,
        observed_at=now,
        received_at=now,
        processed_at=now,
        timestamp_precision="ms",
        raw_payload={"u": 1, "pu": 0},
    )
    import sqlite3

    db = sqlite3.connect(journal.path)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("DELETE FROM order_book_events")
    db.close()


def test_order_book_sequence_state_is_restored_after_restart(tmp_path):
    path = tmp_path / "book.sqlite3"
    journal = OrderBookJournal(path)
    now = datetime.now(UTC)
    journal.record_snapshot(
        source="bybit",
        instrument="BTCUSDT",
        bids=[["99", "2"]],
        asks=[["101", "3"]],
        observed_at=now - timedelta(milliseconds=100),
        received_at=now - timedelta(milliseconds=50),
        processed_at=now,
        timestamp_precision="ms",
        source_clock="BYBIT_ORDERBOOK",
        sequence=700,
        raw_payload={"u": 700},
        as_of=now,
        max_age_seconds=5,
    )
    journal.record_diff(
        source="bybit",
        instrument="BTCUSDT",
        sequence=705,
        previous_sequence=700,
        observed_at=now,
        received_at=now,
        processed_at=now,
        timestamp_precision="ms",
        raw_payload={"u": 705, "pu": 700},
    )

    restarted = OrderBookJournal(path)
    state = restarted.sequence_state("bybit", "BTCUSDT")
    assert state.state == "SYNCHRONIZED"
    assert state.last_sequence == 705
    next_update = restarted.record_diff(
        source="bybit",
        instrument="BTCUSDT",
        sequence=710,
        previous_sequence=705,
        observed_at=now,
        received_at=now,
        processed_at=now,
        timestamp_precision="ms",
        raw_payload={"u": 710, "pu": 705},
    )
    assert next_update["accepted"] is True


def test_order_book_gap_state_survives_restart(tmp_path):
    path = tmp_path / "book.sqlite3"
    journal = OrderBookJournal(path)
    now = datetime.now(UTC)
    journal.record_snapshot(
        source="okx",
        instrument="BTC-USDT-SWAP",
        bids=[["99", "2"]],
        asks=[["101", "3"]],
        observed_at=now - timedelta(milliseconds=100),
        received_at=now - timedelta(milliseconds=50),
        processed_at=now,
        timestamp_precision="ms",
        source_clock="OKX_ORDERBOOK",
        sequence=800,
        raw_payload={"seqId": 800},
        as_of=now,
        max_age_seconds=5,
    )
    journal.record_diff(
        source="okx",
        instrument="BTC-USDT-SWAP",
        sequence=805,
        previous_sequence=801,
        observed_at=now,
        received_at=now,
        processed_at=now,
        timestamp_precision="ms",
        raw_payload={"seqId": 805, "prevSeqId": 801},
    )

    restarted = OrderBookJournal(path)
    state = restarted.sequence_state("okx", "BTC-USDT-SWAP")
    assert state.state == "RESNAPSHOT_REQUIRED"
    assert state.last_sequence == 800


def test_bybit_update_id_journal_uses_consecutive_u_without_source_previous_pointer(tmp_path):
    path = tmp_path / "bybit-book.sqlite3"
    journal = OrderBookJournal(path)
    now = datetime.now(UTC)
    snapshot = journal.record_snapshot(
        source="bybit",
        instrument="BTCUSDT",
        bids=[["99", "2"]],
        asks=[["101", "3"]],
        observed_at=now - timedelta(milliseconds=10),
        received_at=now,
        processed_at=now,
        timestamp_precision="ms",
        source_clock="BYBIT_ORDERBOOK_CTS",
        sequence=100,
        raw_payload={"type": "snapshot", "data": {"u": 100}},
        as_of=now,
        max_age_seconds=5,
    )
    assert snapshot["pit_eligible"] is True

    def delta(update_id):
        return journal.record_bybit_delta(
            source="bybit",
            instrument="BTCUSDT",
            update_id=update_id,
            observed_at=now,
            received_at=now,
            processed_at=now,
            timestamp_precision="ms",
            raw_payload={"type": "delta", "data": {"u": update_id, "seq": 9000 + update_id}},
            reconstruction_accepted=True,
            reconstruction_reason="delta applied",
        )

    accepted = delta(101)
    assert accepted["accepted"] is True
    assert journal.read()[-1]["previous_sequence"] is None

    duplicate = delta(101)
    assert duplicate["accepted"] is False
    assert duplicate["sequence_state"] == "SYNCHRONIZED"
    restarted = OrderBookJournal(path)
    assert restarted.sequence_state("bybit", "BTCUSDT").state == "SYNCHRONIZED"
    assert restarted.sequence_state("bybit", "BTCUSDT").last_sequence == 101

    gap = restarted.record_bybit_delta(
        source="bybit",
        instrument="BTCUSDT",
        update_id=103,
        observed_at=now,
        received_at=now,
        processed_at=now,
        timestamp_precision="ms",
        raw_payload={"data": {"u": 103}},
        reconstruction_accepted=False,
        reconstruction_reason="update-ID gap",
    )
    assert gap["accepted"] is False
    assert gap["sequence_state"] == "RESNAPSHOT_REQUIRED"
    restored_gap = OrderBookJournal(path).sequence_state("bybit", "BTCUSDT")
    assert restored_gap.state == "RESNAPSHOT_REQUIRED"
    assert restored_gap.last_sequence == 101


def test_bybit_stream_reset_invalidates_persisted_snapshot(tmp_path):
    path = tmp_path / "bybit-reset.sqlite3"
    journal = OrderBookJournal(path)
    now = datetime.now(UTC)
    journal.record_snapshot(
        source="bybit",
        instrument="BTCUSDT",
        bids=[["99", "2"]],
        asks=[["101", "3"]],
        observed_at=now,
        received_at=now,
        processed_at=now,
        timestamp_precision="ms",
        source_clock="BYBIT_ORDERBOOK_CTS",
        sequence=10,
        raw_payload={"data": {"u": 10}},
        as_of=now,
        max_age_seconds=5,
    )
    journal.invalidate_stream(
        source="bybit",
        instrument="BTCUSDT",
        received_at=now,
        reason="test reconnect boundary",
    )
    restored = OrderBookJournal(path).sequence_state("bybit", "BTCUSDT")
    assert restored.state == "WAITING_FOR_SNAPSHOT"
    assert restored.last_sequence is None
