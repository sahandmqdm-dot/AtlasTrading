"""Provider-neutral trade event contract and fail-closed integrity audit.

Trade IDs are deduplicated within one source/instrument/channel stream. Sequence
continuity is enforced only when the caller confirms that the provider guarantees
a contiguous sequence for that exact stream. REST history has no sequence rule.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from atlas.market_data.temporal_integrity import (
    TemporalIntegrityReport,
    TemporalObservation,
    audit_temporal_observations,
)


@dataclass(frozen=True, slots=True)
class TradeObservation:
    source: str
    instrument: str
    channel: str
    trade_id: str | None
    event_time: datetime | None
    received_at: datetime
    processed_at: datetime
    timestamp_precision: str | None
    price: Decimal
    quantity: Decimal
    side: str
    source_clock: str = "EXCHANGE"
    source_timezone: str = "UTC"
    sequence: int | None = None
    raw_payload_hash: str | None = None
    raw_payload: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class TradeIntegrityReport:
    state: str
    observation_count: int
    duplicate_trade_ids: int
    temporal: TemporalIntegrityReport
    errors: tuple[str, ...]
    warnings: tuple[str, ...]

    @property
    def pit_eligible(self) -> bool:
        return self.state == "PASS"


def _positive_decimal(value: object, label: str) -> Decimal:
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"{label} must be a valid decimal") from exc
    if not parsed.is_finite() or parsed <= 0:
        raise ValueError(f"{label} must be finite and positive")
    return parsed


def audit_trade_events(
    trades: Iterable[TradeObservation],
    *,
    as_of: datetime,
    max_event_age_seconds: float,
    max_future_skew_seconds: float = 5.0,
    max_receive_latency_seconds: float | None = None,
    sequence_guaranteed: bool = False,
) -> TradeIntegrityReport:
    """Audit an ordered trade stream without repairing or reordering it.

    Missing exchange event time is a hard failure. received_at is never used as
    a substitute. REST trade-history callers should leave sequence_guaranteed
    false; set it true only for a provider-documented contiguous stream.
    """
    rows = tuple(trades)
    errors: list[str] = []
    warnings: list[str] = []
    temporal_rows: list[TemporalObservation] = []
    seen_trade_ids: set[tuple[str, str, str, str]] = set()
    duplicate_ids = 0

    for index, trade in enumerate(rows):
        if not isinstance(trade, TradeObservation):
            errors.append(f"trade[{index}]: unsupported observation type")
            continue

        source = trade.source.strip()
        instrument = trade.instrument.strip()
        channel = trade.channel.strip()
        if not source or not instrument or not channel:
            errors.append(f"trade[{index}]: source, instrument and channel are required")

        trade_id = trade.trade_id.strip() if isinstance(trade.trade_id, str) else ""
        if not trade_id:
            errors.append(f"trade[{index}]: stable source trade_id is required")
        else:
            scoped_id = (source.lower(), instrument.upper(), channel.lower(), trade_id)
            if scoped_id in seen_trade_ids:
                duplicate_ids += 1
            else:
                seen_trade_ids.add(scoped_id)

        try:
            _positive_decimal(trade.price, f"trade[{index}].price")
        except ValueError as exc:
            errors.append(str(exc))
        try:
            _positive_decimal(trade.quantity, f"trade[{index}].quantity")
        except ValueError as exc:
            errors.append(str(exc))

        if not isinstance(trade.side, str) or trade.side.strip().lower() not in {"buy", "sell"}:
            errors.append(f"trade[{index}]: side must be buy or sell")

        if trade.event_time is None:
            errors.append(
                f"trade[{index}]: exchange event_time is required; "
                "receipt-time fallback is forbidden"
            )
            continue
        if trade.timestamp_precision not in {"s", "ms", "us", "ns"}:
            errors.append(f"trade[{index}]: supported source timestamp precision is required")
            continue
        if not trade.source_clock.strip() or not trade.source_timezone.strip():
            errors.append(f"trade[{index}]: source clock and timezone are required")
            continue

        temporal_rows.append(
            TemporalObservation(
                source=source,
                instrument=instrument,
                channel=channel,
                event_time=trade.event_time,
                received_at=trade.received_at,
                processed_at=trade.processed_at,
                timestamp_precision=trade.timestamp_precision,
                source_timezone=trade.source_timezone,
                source_clock=trade.source_clock,
                event_id=trade_id or None,
                sequence=trade.sequence,
            )
        )

    if duplicate_ids:
        errors.append(f"duplicate source trade IDs: {duplicate_ids}")
    if not rows:
        errors.append("empty trade event stream")

    if temporal_rows:
        temporal = audit_temporal_observations(
            temporal_rows,
            as_of=as_of,
            max_event_age_seconds=max_event_age_seconds,
            max_future_skew_seconds=max_future_skew_seconds,
            max_receive_latency_seconds=max_receive_latency_seconds,
            require_sequence=sequence_guaranteed,
        )
        errors.extend(temporal.errors)
        warnings.extend(temporal.warnings)
        if len(temporal_rows) != len(rows):
            errors.append("one or more trade events lack auditable temporal provenance")
    else:
        temporal = TemporalIntegrityReport(
            state="BLOCKED",
            observation_count=0,
            duplicate_event_ids=0,
            out_of_order_events=0,
            sequence_gaps=0,
            sequence_regressions=0,
            max_receive_latency_ms=None,
            max_processing_latency_ms=None,
            errors=("no trade events have complete temporal provenance",),
            warnings=(),
        )

    state = "PASS" if not errors and temporal.state == "PASS" else "BLOCKED"
    return TradeIntegrityReport(
        state=state,
        observation_count=len(rows),
        duplicate_trade_ids=duplicate_ids,
        temporal=temporal,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )
