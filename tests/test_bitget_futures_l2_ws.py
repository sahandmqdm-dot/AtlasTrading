from datetime import datetime, timezone

import pytest

from scripts.android.collect_bitget_futures_l2_ws import SequenceBook, global_feed_is_stale, quote_age_is_fresh


def frame(action, seq, pseq, bids, asks, symbol="BTCUSDT", ts=1796328000000):
    return {
        "action": action,
        "arg": {"instType": "usdt-futures", "topic": "books50", "symbol": symbol},
        "data": [{"seq": str(seq), "pseq": str(pseq), "ts": str(ts),
                  "b": bids, "a": asks}],
    }


def test_snapshot_then_first_update_range_and_incremental_mutation():
    book = SequenceBook("BTCUSDT", depth=3)
    book.apply(frame("snapshot", 100, 0,
                     [["100", "2"], ["99", "3"]],
                     [["101", "4"], ["102", "5"]]))
    # Snapshot seq must be inside [pseq, seq], not necessarily equal pseq.
    book.apply(frame("update", 105, 98, [["100", "0"], ["98", "7"]],
                     [["101", "6"]], ts=1796328000010))
    assert book.valid
    assert book.seq == 105
    bids, asks = book.materialized()
    assert bids == [[99.0, 3.0], [98.0, 7.0]]
    assert asks[0] == [101.0, 6.0]


def test_subsequent_update_requires_exact_previous_sequence():
    book = SequenceBook("BTCUSDT")
    book.apply(frame("snapshot", 100, 0, [["100", "1"]], [["101", "1"]]))
    book.apply(frame("update", 102, 99, [], []))
    with pytest.raises(ValueError, match="sequence_gap"):
        book.apply(frame("update", 103, 101, [], []))
    assert not book.valid


def test_update_before_snapshot_is_rejected():
    book = SequenceBook("BTCUSDT")
    with pytest.raises(ValueError, match="update_without_snapshot"):
        book.apply(frame("update", 101, 100, [], []))


def test_wrong_symbol_is_rejected():
    book = SequenceBook("BTCUSDT")
    with pytest.raises(ValueError, match="symbol mismatch"):
        book.apply(frame("snapshot", 100, 0, [["100", "1"]], [["101", "1"]],
                         symbol="ETHUSDT"))


def test_invalid_first_update_range_invalidates_book():
    book = SequenceBook("BTCUSDT")
    book.apply(frame("snapshot", 100, 0, [["100", "1"]], [["101", "1"]]))
    with pytest.raises(ValueError, match="first_update_range_mismatch"):
        book.apply(frame("update", 105, 101, [], []))
    assert not book.valid


def test_stale_exchange_quote_is_not_fresh_but_does_not_change_sequence_policy():
    assert quote_age_is_fresh(3.0, 10.0) is True
    assert quote_age_is_fresh(10.0, 10.0) is True
    assert quote_age_is_fresh(10.001, 10.0) is False
    assert quote_age_is_fresh(-0.001, 10.0) is False


def test_global_stale_watchdog_waits_until_all_symbols_are_stale():
    last_fresh = {"BTCUSDT": 10.0, "ETHUSDT": 10.0, "SOLUSDT": 25.0}
    assert global_feed_is_stale(last_fresh, 35.0, 30.0) is False
    assert global_feed_is_stale(last_fresh, 55.0, 30.0) is True
    assert global_feed_is_stale({}, 100.0, 30.0) is False


def test_global_stale_watchdog_does_not_trip_for_one_stale_symbol():
    last_fresh = {"BTCUSDT": 1.0, "ETHUSDT": 50.0, "SOLUSDT": 50.0}
    assert global_feed_is_stale(last_fresh, 60.0, 30.0) is False
