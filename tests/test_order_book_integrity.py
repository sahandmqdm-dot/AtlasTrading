from datetime import UTC, datetime, timedelta

from atlas.market_data.order_book_integrity import audit_order_book_snapshot


BASE = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


def _audit(**overrides):
    args = {
        "source": "nobitex",
        "instrument": "BTCIRT",
        "bids": [(99, 2), (98, 3)],
        "asks": [(101, 1), (102, 4)],
        "observed_at": BASE - timedelta(seconds=1),
        "received_at": BASE - timedelta(milliseconds=500),
        "processed_at": BASE - timedelta(milliseconds=400),
        "timestamp_precision": "ms",
        "as_of": BASE,
        "max_age_seconds": 5,
        "source_clock": "NOBITEX_ORDERBOOK_LAST_UPDATE",
    }
    args.update(overrides)
    return audit_order_book_snapshot(**args)


def test_rest_snapshot_passes_without_sequence_continuity_requirement():
    result = _audit()
    assert result.state == "PASS"
    assert result.pit_eligible
    assert result.best_bid == 99
    assert result.best_ask == 101
    assert result.spread == 2
    assert result.spread_bps > 0


def test_rest_snapshot_missing_exchange_time_blocks_pit():
    result = _audit(observed_at=None, timestamp_precision=None)
    assert result.state == "BLOCKED"
    assert not result.pit_eligible


def test_stale_snapshot_is_blocked():
    result = _audit(observed_at=BASE - timedelta(seconds=30))
    assert result.state == "BLOCKED"
    assert any("stale" in error for error in result.temporal.errors)


def test_crossed_book_is_blocked():
    result = _audit(bids=[(102, 2)], asks=[(101, 1)])
    assert result.state == "BLOCKED"
    assert "order book is crossed" in result.level_errors


def test_unsorted_levels_are_blocked_not_silently_sorted():
    result = _audit(bids=[(98, 2), (99, 1)])
    assert result.state == "BLOCKED"
    assert "bid levels must be sorted descending" in result.level_errors


def test_diff_stream_requires_contiguous_sequence():
    result = _audit(
        snapshot_kind="DIFF_STREAM",
        sequence=105,
        previous_sequence=103,
    )
    assert result.state == "BLOCKED"
    assert any("not contiguous" in error for error in result.temporal.errors)


def test_diff_stream_accepts_contiguous_sequence():
    result = _audit(
        snapshot_kind="DIFF_STREAM",
        sequence=105,
        previous_sequence=104,
    )
    assert result.state == "PASS"


def test_invalid_snapshot_kind_is_rejected():
    import pytest

    with pytest.raises(ValueError, match="snapshot_kind"):
        _audit(snapshot_kind="UNKNOWN")
