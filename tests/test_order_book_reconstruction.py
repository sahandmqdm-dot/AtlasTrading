from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.order_book_reconstruction import OrderBookReconstructor


def times():
    now = datetime.now(UTC)
    return {
        "observed_at": now - timedelta(milliseconds=100),
        "received_at": now - timedelta(milliseconds=50),
        "processed_at": now - timedelta(milliseconds=10),
        "timestamp_precision": "ms",
        "source_clock": "TEST_EXCHANGE_BOOK",
        "as_of": now,
        "max_age_seconds": 5,
    }


def book():
    return OrderBookReconstructor(source="test", instrument="BTCUSDT")


def install(target):
    return target.install_snapshot(
        bids=[["99", "2"], ["98", "3"]],
        asks=[["101", "4"], ["102", "5"]],
        sequence=100,
        **times(),
    )


def test_snapshot_installs_and_is_readable_in_price_order():
    target = book()
    result = install(target)
    assert result.accepted is True
    assert result.state == "SYNCHRONIZED"
    snapshot = target.snapshot()
    assert snapshot["bids"][0] == (Decimal("99"), Decimal("2"))
    assert snapshot["asks"][0] == (Decimal("101"), Decimal("4"))


def test_delta_updates_and_deletes_price_levels():
    target = book()
    install(target)
    result = target.apply_delta(
        previous_sequence=100,
        sequence=105,
        bids=[["99", "0"], ["100", "1.5"]],
        asks=[["101", "0"], ["103", "2"]],
        **times(),
    )
    assert result.accepted is True
    snapshot = target.snapshot()
    assert snapshot["bids"][0] == (Decimal("100"), Decimal("1.5"))
    assert snapshot["asks"][0] == (Decimal("102"), Decimal("5"))


def test_sequence_gap_blocks_delta_and_book_consumption():
    target = book()
    install(target)
    result = target.apply_delta(
        previous_sequence=99,
        sequence=106,
        bids=[["100", "1"]],
        asks=[],
        **times(),
    )
    assert result.accepted is False
    assert result.state == "RESNAPSHOT_REQUIRED"
    with pytest.raises(RuntimeError, match="not synchronized"):
        target.snapshot()


def test_crossed_delta_rolls_back_and_requires_resnapshot():
    target = book()
    install(target)
    before = target.snapshot()
    result = target.apply_delta(
        previous_sequence=100,
        sequence=101,
        bids=[["102", "5"]],
        asks=[],
        **times(),
    )
    assert result.accepted is False
    assert "crossed" in result.reason
    assert target.sequence.state == "RESNAPSHOT_REQUIRED"
    assert target._bids == dict(before["bids"])
    assert target._asks == dict(before["asks"])


def test_stale_delta_rolls_back_and_requires_resnapshot():
    target = book()
    install(target)
    old = datetime.now(UTC) - timedelta(minutes=2)
    result = target.apply_delta(
        previous_sequence=100,
        sequence=101,
        bids=[["99", "3"]],
        asks=[],
        observed_at=old,
        received_at=old,
        processed_at=old,
        timestamp_precision="ms",
        source_clock="TEST_EXCHANGE_BOOK",
        as_of=datetime.now(UTC),
        max_age_seconds=5,
    )
    assert result.accepted is False
    assert "stale" in result.reason
    assert target.sequence.state == "RESNAPSHOT_REQUIRED"


def test_invalid_snapshot_cannot_be_consumed():
    target = book()
    now = datetime.now(UTC)
    result = target.install_snapshot(
        bids=[["102", "2"]],
        asks=[["101", "3"]],
        sequence=100,
        observed_at=now,
        received_at=now,
        processed_at=now,
        timestamp_precision="ms",
        source_clock="TEST_EXCHANGE_BOOK",
        as_of=now,
        max_age_seconds=5,
    )
    assert result.accepted is False
    with pytest.raises(RuntimeError):
        target.snapshot()
