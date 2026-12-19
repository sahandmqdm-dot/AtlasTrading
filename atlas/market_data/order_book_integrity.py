"""Fail-closed integrity checks for REST order-book snapshots.

A REST snapshot is not a diff stream: sequence continuity is not required unless
the provider explicitly identifies the payload as a sequenced diff event.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Iterable

from atlas.market_data.temporal_integrity import (
    TemporalIntegrityReport,
    TemporalObservation,
    audit_temporal_observations,
)


@dataclass(frozen=True, slots=True)
class OrderBookIntegrityResult:
    state: str
    temporal: TemporalIntegrityReport
    level_errors: tuple[str, ...]
    best_bid: Decimal | None
    best_ask: Decimal | None
    spread: Decimal | None
    spread_bps: Decimal | None

    @property
    def pit_eligible(self) -> bool:
        return self.state == "PASS"


def _levels(values: Iterable[object], side: str) -> tuple[tuple[Decimal, Decimal], ...]:
    parsed: list[tuple[Decimal, Decimal]] = []
    for index, value in enumerate(values):
        if not isinstance(value, (tuple, list)) or len(value) != 2:
            raise ValueError(f"{side}[{index}] must be a [price, size] pair")
        try:
            price, size = Decimal(str(value[0])), Decimal(str(value[1]))
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise ValueError(f"{side}[{index}] contains invalid decimal values") from exc
        if not price.is_finite() or not size.is_finite() or price <= 0 or size <= 0:
            raise ValueError(f"{side}[{index}] price and size must be finite and positive")
        parsed.append((price, size))
    return tuple(parsed)


def audit_order_book_snapshot(
    *,
    source: str,
    instrument: str,
    bids: Iterable[object],
    asks: Iterable[object],
    observed_at: datetime | None,
    received_at: datetime,
    processed_at: datetime,
    timestamp_precision: str | None,
    as_of: datetime,
    max_age_seconds: float,
    source_clock: str,
    source_timezone: str = "UTC",
    snapshot_kind: str = "REST_SNAPSHOT",
    sequence: int | None = None,
    previous_sequence: int | None = None,
) -> OrderBookIntegrityResult:
    """Audit book shape, temporal provenance and optional diff sequence.

    Missing exchange observation time blocks PIT certification. Local receive
    time is never substituted for it. REST snapshots do not need sequence IDs.
    """
    if snapshot_kind not in {"REST_SNAPSHOT", "DIFF_STREAM"}:
        raise ValueError("snapshot_kind must be REST_SNAPSHOT or DIFF_STREAM")
    level_errors: list[str] = []
    try:
        bid_levels = _levels(bids, "bids")
        ask_levels = _levels(asks, "asks")
    except ValueError as exc:
        bid_levels, ask_levels = (), ()
        level_errors.append(str(exc))

    if not bid_levels:
        level_errors.append("order book has no valid bid levels")
    if not ask_levels:
        level_errors.append("order book has no valid ask levels")
    if bid_levels and any(
        bid_levels[i][0] < bid_levels[i + 1][0]
        for i in range(len(bid_levels) - 1)
    ):
        level_errors.append("bid levels must be sorted descending")
    if ask_levels and any(
        ask_levels[i][0] > ask_levels[i + 1][0]
        for i in range(len(ask_levels) - 1)
    ):
        level_errors.append("ask levels must be sorted ascending")

    best_bid = max((price for price, _ in bid_levels), default=None)
    best_ask = min((price for price, _ in ask_levels), default=None)
    spread = best_ask - best_bid if best_bid is not None and best_ask is not None else None
    spread_bps = (
        spread / ((best_ask + best_bid) / Decimal("2")) * Decimal("10000")
        if spread is not None and best_ask is not None and best_bid is not None
        and (best_ask + best_bid) > 0 else None
    )
    if spread is not None and spread < 0:
        level_errors.append("order book is crossed")

    if observed_at is None or timestamp_precision is None:
        temporal = TemporalIntegrityReport(
            state="BLOCKED", observation_count=1,
            duplicate_event_ids=0, out_of_order_events=0,
            sequence_gaps=0, sequence_regressions=0,
            max_receive_latency_ms=None, max_processing_latency_ms=None,
            errors=("exchange observation timestamp and precision are required for PIT",),
            warnings=(),
        )
    else:
        observation = TemporalObservation(
            source=source,
            instrument=instrument,
            channel="order_book",
            event_time=observed_at,
            received_at=received_at,
            processed_at=processed_at,
            timestamp_precision=timestamp_precision,
            source_timezone=source_timezone,
            source_clock=source_clock,
            sequence=sequence if snapshot_kind == "DIFF_STREAM" else None,
        )
        temporal = audit_temporal_observations(
            [observation],
            as_of=as_of,
            max_event_age_seconds=max_age_seconds,
            require_sequence=snapshot_kind == "DIFF_STREAM",
        )
        if snapshot_kind == "DIFF_STREAM":
            if sequence is None or previous_sequence is None:
                temporal = TemporalIntegrityReport(
                    state="BLOCKED", observation_count=1,
                    duplicate_event_ids=temporal.duplicate_event_ids,
                    out_of_order_events=temporal.out_of_order_events,
                    sequence_gaps=temporal.sequence_gaps,
                    sequence_regressions=temporal.sequence_regressions,
                    max_receive_latency_ms=temporal.max_receive_latency_ms,
                    max_processing_latency_ms=temporal.max_processing_latency_ms,
                    errors=temporal.errors + ("diff stream requires current and previous sequence",),
                    warnings=temporal.warnings,
                )
            elif sequence != previous_sequence + 1:
                temporal = TemporalIntegrityReport(
                    state="BLOCKED", observation_count=1,
                    duplicate_event_ids=temporal.duplicate_event_ids,
                    out_of_order_events=temporal.out_of_order_events,
                    sequence_gaps=temporal.sequence_gaps,
                    sequence_regressions=temporal.sequence_regressions,
                    max_receive_latency_ms=temporal.max_receive_latency_ms,
                    max_processing_latency_ms=temporal.max_processing_latency_ms,
                    errors=temporal.errors + ("diff stream sequence is not contiguous",),
                    warnings=temporal.warnings,
                )

    state = "PASS" if temporal.state == "PASS" and not level_errors else "BLOCKED"
    return OrderBookIntegrityResult(
        state=state,
        temporal=temporal,
        level_errors=tuple(level_errors),
        best_bid=best_bid,
        best_ask=best_ask,
        spread=spread,
        spread_bps=spread_bps,
    )
