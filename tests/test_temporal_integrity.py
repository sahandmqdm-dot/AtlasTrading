from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from atlas.market_data.temporal_integrity import (
    TemporalIntegrityError,
    TemporalObservation,
    audit_ohlcv_batch,
    audit_temporal_observations,
)


BASE = datetime(2026, 12, 19, 3, 0, tzinfo=UTC)


def observation(offset: int, *, event_id: str | None = None, sequence: int | None = None,
                event_delta: int = 0, received_delta: int = 1, processed_delta: int = 2,
                timezone: str = "UTC") -> TemporalObservation:
    return TemporalObservation(
        source="test-exchange", instrument="BTCUSDT", channel="trades",
        event_time=BASE + timedelta(seconds=offset + event_delta),
        received_at=BASE + timedelta(seconds=offset + received_delta),
        processed_at=BASE + timedelta(seconds=offset + processed_delta),
        timestamp_precision="ms", source_timezone=timezone,
        source_clock="EXCHANGE_EVENT_CLOCK", event_id=event_id,
        sequence=sequence,
    )


def test_valid_stream_preserves_event_receive_and_processing_clocks():
    report = audit_temporal_observations(
        [observation(0, event_id="a", sequence=10), observation(3, event_id="b", sequence=11)],
        as_of=BASE + timedelta(seconds=5), max_event_age_seconds=10,
        max_receive_latency_seconds=2, require_sequence=True,
    )
    assert report.state == "PASS"
    assert report.max_receive_latency_ms == 1000.0
    assert report.max_processing_latency_ms == 1000.0


def test_duplicate_event_ids_block_stream():
    report = audit_temporal_observations(
        [observation(0, event_id="same"), observation(3, event_id="same")],
        as_of=BASE + timedelta(seconds=5), max_event_age_seconds=10,
    )
    assert report.state == "BLOCKED"
    assert report.duplicate_event_ids == 1


def test_out_of_order_events_are_not_silently_sorted():
    report = audit_temporal_observations(
        [observation(3), observation(0)],
        as_of=BASE + timedelta(seconds=5), max_event_age_seconds=10,
    )
    assert report.state == "BLOCKED"
    assert report.out_of_order_events == 1


def test_sequence_gap_warns_or_blocks_under_strict_policy():
    rows = [observation(0, sequence=4), observation(3, sequence=7)]
    permissive = audit_temporal_observations(
        rows, as_of=BASE + timedelta(seconds=5), max_event_age_seconds=10,
    )
    strict = audit_temporal_observations(
        rows, as_of=BASE + timedelta(seconds=5), max_event_age_seconds=10,
        require_sequence=True,
    )
    assert permissive.state == "PASS"
    assert permissive.sequence_gaps == 2
    assert strict.state == "BLOCKED"


def test_stale_and_future_dated_events_block_stream():
    stale = audit_temporal_observations(
        [observation(0)], as_of=BASE + timedelta(seconds=50), max_event_age_seconds=10,
    )
    future = audit_temporal_observations(
        [observation(0, event_delta=20)], as_of=BASE + timedelta(seconds=5),
        max_event_age_seconds=10, max_future_skew_seconds=2,
    )
    assert stale.state == "BLOCKED"
    assert future.state == "BLOCKED"


def test_naive_timestamp_is_rejected_as_invalid_provenance():
    row = observation(0)
    invalid = TemporalObservation(
        source=row.source, instrument=row.instrument, channel=row.channel,
        event_time=row.event_time.replace(tzinfo=None), received_at=row.received_at,
        processed_at=row.processed_at, timestamp_precision=row.timestamp_precision,
    )
    report = audit_temporal_observations(
        [invalid], as_of=BASE + timedelta(seconds=5), max_event_age_seconds=10,
    )
    assert report.state == "BLOCKED"
    assert any("timezone-aware" in error for error in report.errors)


def test_invalid_age_policy_rejected():
    with pytest.raises(ValueError):
        audit_temporal_observations([], as_of=BASE, max_event_age_seconds=0)


def test_ohlcv_open_time_is_not_misreported_as_exchange_receive_latency():
    candle = SimpleNamespace(
        timestamp=BASE,
        received_at=BASE + timedelta(seconds=61),
        processed_at=BASE + timedelta(seconds=62),
        timestamp_precision="ms",
        timestamp_semantics="CANDLE_OPEN_TIME",
        source="okx",
        symbol="BTCUSDT",
        timeframe="1m",
        source_timezone="UTC",
        source_clock="OKX_CANDLE_OPEN_TIME",
    )
    report = audit_ohlcv_batch(
        [candle],
        as_of=BASE + timedelta(seconds=120),
        timeframe_seconds=60,
        max_closed_age_seconds=180,
    )
    assert report.state == "PASS"
    assert report.max_receive_latency_ms is None
    assert report.max_processing_latency_ms == 1000.0


def test_ohlcv_missing_receipt_provenance_blocks_pit_certification():
    candle = SimpleNamespace(
        timestamp=BASE,
        received_at=None,
        processed_at=BASE + timedelta(seconds=62),
        timestamp_precision="ms",
        timestamp_semantics="CANDLE_OPEN_TIME",
        source="okx",
        symbol="BTCUSDT",
        timeframe="1m",
        source_timezone="UTC",
        source_clock="OKX_CANDLE_OPEN_TIME",
    )
    report = audit_ohlcv_batch(
        [candle],
        as_of=BASE + timedelta(seconds=120),
        timeframe_seconds=60,
        max_closed_age_seconds=180,
    )
    assert report.state == "BLOCKED"
    assert any("receipt timestamp is missing" in error for error in report.errors)
