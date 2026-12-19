from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.trade_integrity import TradeObservation, audit_trade_events


NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)


def trade(**overrides):
    values = {
        "source": "BYBIT",
        "instrument": "BTCUSDT",
        "channel": "public_trades",
        "trade_id": "t-1001",
        "event_time": NOW - timedelta(seconds=1),
        "received_at": NOW - timedelta(milliseconds=800),
        "processed_at": NOW - timedelta(milliseconds=700),
        "timestamp_precision": "ms",
        "price": Decimal("90000.10"),
        "quantity": Decimal("0.002"),
        "side": "buy",
    }
    values.update(overrides)
    return TradeObservation(**values)


def audit(rows, **kwargs):
    return audit_trade_events(
        rows,
        as_of=NOW,
        max_event_age_seconds=10,
        **kwargs,
    )


def test_valid_trade_event_passes_and_preserves_decimal_precision():
    report = audit([trade()])
    assert report.state == "PASS"
    assert report.pit_eligible is True
    assert report.observation_count == 1


def test_duplicate_trade_id_blocks_stream():
    report = audit([trade(), trade(trade_id="t-1001", event_time=NOW)])
    assert report.state == "BLOCKED"
    assert report.duplicate_trade_ids == 1


def test_missing_trade_id_blocks_stream():
    report = audit([trade(trade_id=None)])
    assert report.state == "BLOCKED"
    assert any("trade_id is required" in error for error in report.errors)


def test_missing_event_time_never_falls_back_to_received_at():
    report = audit([trade(event_time=None)])
    assert report.state == "BLOCKED"
    assert any("receipt-time fallback is forbidden" in error for error in report.errors)


@pytest.mark.parametrize("price", [Decimal("0"), Decimal("-1"), Decimal("NaN"), "bad"])
def test_invalid_price_blocks_stream(price):
    assert audit([trade(price=price)]).state == "BLOCKED"


@pytest.mark.parametrize("quantity", [Decimal("0"), Decimal("-1"), Decimal("Infinity")])
def test_invalid_quantity_blocks_stream(quantity):
    assert audit([trade(quantity=quantity)]).state == "BLOCKED"


@pytest.mark.parametrize("side", ["", "long", "BUYER", None])
def test_invalid_side_blocks_stream(side):
    assert audit([trade(side=side)]).state == "BLOCKED"


def test_invalid_timestamp_precision_blocks_stream():
    assert audit([trade(timestamp_precision="unknown")]).state == "BLOCKED"


def test_stale_trade_blocks_stream():
    old = NOW - timedelta(seconds=30)
    assert audit([trade(event_time=old, received_at=old, processed_at=old)]).state == "BLOCKED"


def test_future_trade_blocks_stream():
    future = NOW + timedelta(seconds=10)
    assert audit([trade(event_time=future, received_at=future, processed_at=future)]).state == "BLOCKED"


def test_out_of_order_trade_events_block_stream():
    first = trade(trade_id="t-1", event_time=NOW - timedelta(seconds=1))
    second = trade(trade_id="t-2", event_time=NOW - timedelta(seconds=2))
    report = audit([first, second])
    assert report.state == "BLOCKED"
    assert report.temporal.out_of_order_events == 1


def test_rest_history_does_not_require_sequence():
    report = audit([trade(sequence=None)], sequence_guaranteed=False)
    assert report.state == "PASS"


def test_documented_stream_requires_sequence():
    report = audit([trade(sequence=None)], sequence_guaranteed=True)
    assert report.state == "BLOCKED"


def test_documented_stream_sequence_gap_is_blocked():
    first = trade(trade_id="t-1", sequence=10)
    second = trade(trade_id="t-2", sequence=12, event_time=NOW - timedelta(milliseconds=500))
    report = audit([first, second], sequence_guaranteed=True)
    assert report.state == "BLOCKED"
    assert report.temporal.sequence_gaps == 1


def test_trade_ids_are_scoped_to_a_single_stream():
    first = trade()
    second = trade(source="OKX", trade_id="t-1001")
    report = audit([first, second])
    assert report.state == "BLOCKED"
    assert any("mixed source/instrument/channel" in error for error in report.errors)


def test_empty_stream_is_blocked():
    assert audit([]).state == "BLOCKED"
