from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.trade_integrity import TradeObservation
from atlas.market_data.trade_journal import TradeJournal


def observation(trade_id="t-1", *, event_offset=1, raw=None):
    now = datetime.now(UTC)
    return TradeObservation(
        source="bybit",
        instrument="BTCUSDT",
        channel="rest_recent_trades",
        trade_id=trade_id,
        event_time=now - timedelta(seconds=event_offset),
        received_at=now - timedelta(milliseconds=100),
        processed_at=now - timedelta(milliseconds=50),
        timestamp_precision="ms",
        price=Decimal("100.01"),
        quantity=Decimal("0.02"),
        side="buy",
        source_clock="BYBIT_PUBLIC_TRADE_TIME",
        raw_payload_hash=("a" * 64),
        raw_payload=raw or {"execId": trade_id},
    )


def test_journal_persists_raw_payload_and_integrity_result(tmp_path):
    journal = TradeJournal(tmp_path / "trades.sqlite3")
    now = datetime.now(UTC)
    result = journal.append_batch(
        [observation()],
        as_of=now,
        max_event_age_seconds=10,
    )
    assert result.inserted == 1
    assert result.audit.state == "PASS"
    stored = journal.read()
    assert len(stored) == 1
    assert stored[0]["trade_id"] == "t-1"
    assert '"execId":"t-1"' in stored[0]["raw_payload_json"]
    assert stored[0]["audit_state"] == "PASS"


def test_journal_is_idempotent_for_exact_same_observation(tmp_path):
    journal = TradeJournal(tmp_path / "trades.sqlite3")
    item = observation()
    now = datetime.now(UTC)
    first = journal.append_batch([item], as_of=now, max_event_age_seconds=10)
    second = journal.append_batch([item], as_of=now, max_event_age_seconds=10)
    assert first.inserted == 1
    assert second.inserted == 0
    assert second.already_present == 1
    assert journal.count() == 1


def test_repeated_exchange_trade_id_is_retained_as_separate_observation(tmp_path):
    journal = TradeJournal(tmp_path / "trades.sqlite3")
    now = datetime.now(UTC)
    first = observation()
    second = observation(event_offset=2)
    result = journal.append_batch([first, second], as_of=now, max_event_age_seconds=10)
    assert result.inserted == 2
    assert result.audit.state == "BLOCKED"
    assert result.audit.duplicate_trade_ids == 1
    assert journal.count() == 2


def test_missing_nobitex_trade_id_is_retained_but_not_pit_certified(tmp_path):
    journal = TradeJournal(tmp_path / "trades.sqlite3")
    now = datetime.now(UTC)
    item = observation(trade_id=None, raw={"time": 1})
    result = journal.append_batch([item], as_of=now, max_event_age_seconds=10)
    assert result.inserted == 1
    assert result.audit.state == "BLOCKED"
    assert journal.read()[0]["trade_id"] is None


def test_journal_rejects_update_and_delete(tmp_path):
    journal = TradeJournal(tmp_path / "trades.sqlite3")
    now = datetime.now(UTC)
    journal.append_batch([observation()], as_of=now, max_event_age_seconds=10)
    import sqlite3

    db = sqlite3.connect(journal.path)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("UPDATE trade_observations SET side='sell'")
    db.rollback()
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("DELETE FROM trade_observations")
    db.close()
