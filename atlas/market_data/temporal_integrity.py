"""Provider-neutral temporal provenance and integrity audit.

Exchange event time is never inferred from local receipt time. This module is
pure validation: it does not repair, sort, deduplicate, or mutate observations.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Iterable


_ALLOWED_PRECISIONS = frozenset({"s", "ms", "us", "ns"})


class TemporalIntegrityError(ValueError):
    """An observation violates the temporal provenance contract."""


@dataclass(frozen=True, slots=True)
class TemporalObservation:
    source: str
    instrument: str
    channel: str
    event_time: datetime
    received_at: datetime
    processed_at: datetime
    timestamp_precision: str
    source_timezone: str = "UTC"
    source_clock: str = "EXCHANGE"
    event_id: str | None = None
    sequence: int | None = None
    event_time_semantics: str = "EVENT_TIME"
    event_duration_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class TemporalIntegrityReport:
    state: str
    observation_count: int
    duplicate_event_ids: int
    out_of_order_events: int
    sequence_gaps: int
    sequence_regressions: int
    max_receive_latency_ms: float | None
    max_processing_latency_ms: float | None
    errors: tuple[str, ...]
    warnings: tuple[str, ...]


def _aware_utc(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise TemporalIntegrityError(f"{label} must be timezone-aware")
    return value.astimezone(UTC)


def audit_temporal_observations(
    observations: Iterable[TemporalObservation],
    *,
    as_of: datetime,
    max_event_age_seconds: float,
    max_future_skew_seconds: float = 5.0,
    max_receive_latency_seconds: float | None = None,
    require_sequence: bool = False,
) -> TemporalIntegrityReport:
    """Audit one ordered source/channel stream without silently repairing it."""
    cutoff = _aware_utc(as_of, "as_of")
    if max_event_age_seconds <= 0 or max_future_skew_seconds < 0:
        raise ValueError("event age must be positive and future skew non-negative")
    if max_receive_latency_seconds is not None and max_receive_latency_seconds <= 0:
        raise ValueError("max_receive_latency_seconds must be positive")

    rows = tuple(observations)
    errors: list[str] = []
    warnings: list[str] = []
    seen_ids: set[str] = set()
    duplicate_ids = out_of_order = sequence_gaps = sequence_regressions = 0
    max_receive_ms: float | None = None
    max_processing_ms: float | None = None
    previous_event: datetime | None = None
    previous_sequence: int | None = None
    stream_identity: tuple[str, str, str] | None = None

    for index, row in enumerate(rows):
        if not isinstance(row, TemporalObservation):
            errors.append(f"row[{index}]: unsupported observation type")
            continue
        identity = (row.source.strip().lower(), row.instrument.strip().upper(), row.channel.strip().lower())
        if not all(identity):
            errors.append(f"row[{index}]: source, instrument and channel are required")
        if stream_identity is None:
            stream_identity = identity
        elif identity != stream_identity:
            errors.append("mixed source/instrument/channel streams must be audited separately")
        if row.timestamp_precision not in _ALLOWED_PRECISIONS:
            errors.append(f"row[{index}]: unsupported timestamp precision")
        if not row.source_timezone.strip() or not row.source_clock.strip():
            errors.append(f"row[{index}]: source timezone and clock identity are required")
        try:
            event = _aware_utc(row.event_time, f"row[{index}].event_time")
            received = _aware_utc(row.received_at, f"row[{index}].received_at")
            processed = _aware_utc(row.processed_at, f"row[{index}].processed_at")
        except TemporalIntegrityError as exc:
            errors.append(str(exc))
            continue
        if (event - received).total_seconds() > max_future_skew_seconds:
            errors.append(f"row[{index}]: exchange event time exceeds allowed future skew")
        if received > processed:
            errors.append(f"row[{index}]: received_at is after processed_at")
        if max(event, received, processed) > cutoff:
            errors.append(f"row[{index}]: observation is after as_of cutoff")
        if row.event_time_semantics == "CANDLE_OPEN_TIME":
            if row.event_duration_seconds is None or row.event_duration_seconds <= 0:
                errors.append(f"row[{index}]: candle duration is required for open-time semantics")
                age = (cutoff - event).total_seconds()
            else:
                # Candle open time is not its publication/event time. Freshness is
                # measured from the expected candle close, not open-to-receive.
                age = (cutoff - (event + timedelta(seconds=row.event_duration_seconds))).total_seconds()
            receive_latency = None
        elif row.event_time_semantics == "EVENT_TIME":
            age = (cutoff - event).total_seconds()
            receive_latency = (received - event).total_seconds()
        else:
            errors.append(f"row[{index}]: unsupported event-time semantics")
            age = (cutoff - event).total_seconds()
            receive_latency = None
        if age > max_event_age_seconds:
            errors.append(f"row[{index}]: stale source observation ({age:.3f}s old)")
        processing_latency = (processed - received).total_seconds()
        if receive_latency is not None:
            max_receive_ms = max(max_receive_ms or 0.0, receive_latency * 1000.0)
            if max_receive_latency_seconds is not None and receive_latency > max_receive_latency_seconds:
                errors.append(f"row[{index}]: receive latency exceeds policy")
        max_processing_ms = max(max_processing_ms or 0.0, processing_latency * 1000.0)
        if row.event_id:
            if row.event_id in seen_ids:
                duplicate_ids += 1
            seen_ids.add(row.event_id)
        if previous_event is not None and event < previous_event:
            out_of_order += 1
        previous_event = event
        if row.sequence is None:
            if require_sequence:
                errors.append(f"row[{index}]: source sequence is required")
        elif isinstance(row.sequence, bool) or not isinstance(row.sequence, int) or row.sequence < 0:
            errors.append(f"row[{index}]: source sequence must be a non-negative integer")
        else:
            if previous_sequence is not None:
                if row.sequence > previous_sequence + 1:
                    sequence_gaps += row.sequence - previous_sequence - 1
                elif row.sequence <= previous_sequence:
                    sequence_regressions += 1
            previous_sequence = row.sequence

    if duplicate_ids:
        errors.append(f"duplicate source event IDs: {duplicate_ids}")
    if out_of_order:
        errors.append(f"out-of-order exchange events: {out_of_order}")
    if sequence_regressions:
        errors.append(f"source sequence regressions: {sequence_regressions}")
    if sequence_gaps:
        warnings.append(f"source sequence gaps: {sequence_gaps}")
        if require_sequence:
            errors.append("source sequence gap violates strict sequence policy")
    if not rows:
        errors.append("empty temporal observation stream")

    return TemporalIntegrityReport(
        state="PASS" if not errors else "BLOCKED",
        observation_count=len(rows),
        duplicate_event_ids=duplicate_ids,
        out_of_order_events=out_of_order,
        sequence_gaps=sequence_gaps,
        sequence_regressions=sequence_regressions,
        max_receive_latency_ms=round(max_receive_ms, 3) if max_receive_ms is not None else None,
        max_processing_latency_ms=round(max_processing_ms, 3) if max_processing_ms is not None else None,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


def audit_ohlcv_batch(
    candles: Iterable[object],
    *,
    as_of: datetime,
    timeframe_seconds: float,
    max_closed_age_seconds: float,
) -> TemporalIntegrityReport:
    """Audit live OHLCV provenance; candle timestamps mean interval OPEN time.

    Historical backfills should not use this freshness policy. They retain raw
    observations and need a separate as-of/replay certification policy.
    """
    if timeframe_seconds <= 0 or max_closed_age_seconds <= 0:
        raise ValueError("timeframe and closed-age policy must be positive")
    rows = tuple(candles)
    observations: list[TemporalObservation] = []
    missing: list[str] = []
    for index, candle in enumerate(rows):
        received_at = getattr(candle, "received_at", None)
        processed_at = getattr(candle, "processed_at", None)
        precision = getattr(candle, "timestamp_precision", None)
        if received_at is None:
            missing.append(f"candle[{index}]: provider receipt timestamp is missing")
            continue
        if processed_at is None:
            missing.append(f"candle[{index}]: processing timestamp is missing")
            continue
        if precision not in _ALLOWED_PRECISIONS:
            missing.append(f"candle[{index}]: source timestamp precision is missing or invalid")
            continue
        timestamp = getattr(candle, "timestamp", None)
        source = str(getattr(candle, "source", "")).strip()
        symbol = str(getattr(candle, "symbol", "")).strip()
        timeframe = str(getattr(candle, "timeframe", "")).strip()
        semantics = getattr(candle, "timestamp_semantics", None)
        source_clock = str(getattr(candle, "source_clock", "")).strip()
        source_timezone = str(getattr(candle, "source_timezone", "")).strip()
        if semantics != "CANDLE_OPEN_TIME":
            missing.append(f"candle[{index}]: timestamp semantics must explicitly be CANDLE_OPEN_TIME")
            continue
        if (
            not isinstance(timestamp, datetime) or not source or not symbol or not timeframe
            or not source_clock or not source_timezone
        ):
            missing.append(f"candle[{index}]: incomplete source identity or event timestamp")
            continue
        # A deterministic local identity detects duplicate candle bars even when
        # the exchange does not expose a distinct event ID for OHLCV.
        event_id = (
            f"ohlcv:{source}:{symbol}:{timeframe}:"
            f"{timestamp.isoformat()}"
        )
        observations.append(TemporalObservation(
            source=source,
            instrument=symbol,
            channel=f"ohlcv:{timeframe}",
            event_time=timestamp,
            received_at=received_at,
            processed_at=processed_at,
            timestamp_precision=precision,
            source_timezone=str(getattr(candle, "source_timezone", "UTC")),
            source_clock=str(getattr(candle, "source_clock", "EXCHANGE")),
            event_id=event_id,
            event_time_semantics="CANDLE_OPEN_TIME",
            event_duration_seconds=timeframe_seconds,
        ))
    report = audit_temporal_observations(
        observations,
        as_of=as_of,
        max_event_age_seconds=max_closed_age_seconds,
        max_future_skew_seconds=5.0,
    )
    errors = report.errors + tuple(missing)
    if len(observations) != len(rows) and not rows:
        errors += ("empty OHLCV batch",)
    return replace(
        report,
        state="PASS" if not errors else "BLOCKED",
        observation_count=len(rows),
        errors=errors,
    )
