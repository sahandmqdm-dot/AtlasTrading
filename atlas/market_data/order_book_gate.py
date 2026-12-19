"""Fail-closed, read-only PIT gate for reconstructed order-book streams."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _nonnegative_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.isdecimal():
        return int(value)
    return None


@dataclass(frozen=True, slots=True)
class OrderBookGateResult:
    state: str
    pit_eligible: bool
    source: str
    instrument: str
    sequence_state: str
    last_sequence: int | None
    last_event_kind: str | None
    last_event_at: str | None
    event_age_seconds: float | None
    journal_hash_valid: bool
    clock_authority_allowed: bool
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_order_book_pit_gate(
    path: str | Path,
    *,
    source: str,
    instrument: str,
    clock_authority_gate: dict[str, Any],
    now: datetime | None = None,
    max_event_age_seconds: float = 2.0,
) -> OrderBookGateResult:
    """Replay the current stream's durable u-chain and certify only a fresh book.

    The query streams journal rows after the latest connection boundary. Raw
    payload hashes, payload/column agreement, accepted flags, and sequence-state
    transitions are revalidated rather than trusting stored summary columns.
    """
    if not source.strip() or not instrument.strip():
        raise ValueError("source and instrument are required")
    if max_event_age_seconds <= 0:
        raise ValueError("max_event_age_seconds must be positive")
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be timezone-aware")

    reasons: list[str] = []
    clock_allowed = (
        isinstance(clock_authority_gate, dict)
        and clock_authority_gate.get("timestamp_ingestion_allowed") is True
        and clock_authority_gate.get("status") == "PASS_FOR_LOCAL_TIMESTAMPING"
    )
    if not clock_allowed:
        reasons.append("central Clock Authority is not PASS_FOR_LOCAL_TIMESTAMPING")

    db_path = Path(path)
    if not db_path.is_file():
        return OrderBookGateResult(
            state="BLOCKED",
            pit_eligible=False,
            source=source,
            instrument=instrument,
            sequence_state="UNAVAILABLE",
            last_sequence=None,
            last_event_kind=None,
            last_event_at=None,
            event_age_seconds=None,
            journal_hash_valid=False,
            clock_authority_allowed=clock_allowed,
            reasons=tuple(reasons + ["order-book journal does not exist"]),
        )

    db = sqlite3.connect(
        f"file:{db_path.resolve().as_posix()}?mode=ro",
        uri=True,
        timeout=5,
    )
    try:
        db.execute("PRAGMA query_only=ON")
        boundary = db.execute(
            """SELECT rowid FROM order_book_events
               WHERE lower(source)=lower(?) AND upper(instrument)=upper(?)
                 AND event_kind='STREAM_RESET'
               ORDER BY rowid DESC LIMIT 1""",
            (source, instrument),
        ).fetchone()
        if boundary is None:
            return OrderBookGateResult(
                state="BLOCKED",
                pit_eligible=False,
                source=source,
                instrument=instrument,
                sequence_state="WAITING_FOR_SNAPSHOT",
                last_sequence=None,
                last_event_kind=None,
                last_event_at=None,
                event_age_seconds=None,
                journal_hash_valid=False,
                clock_authority_allowed=clock_allowed,
                reasons=tuple(reasons + ["no durable stream-reset boundary exists"]),
            )

        cursor = db.execute(
            """SELECT event_kind,observed_at,received_at,processed_at,sequence,
                      sequence_state,sequence_accepted,integrity_state,
                      raw_payload_hash,raw_payload_json
               FROM order_book_events
               WHERE rowid >= ?
                 AND lower(source)=lower(?) AND upper(instrument)=upper(?)
               ORDER BY rowid ASC""",
            (int(boundary[0]), source, instrument),
        )
        latest_kind: str | None = None
        sequence_state = "WAITING_FOR_SNAPSHOT"
        last_sequence: int | None = None
        accepted_row: tuple[Any, ...] | None = None
        journal_hash_valid = True
        sequence_metadata_valid = True
        event_count = 0

        for row in cursor:
            event_count += 1
            (
                event_kind,
                _observed_at,
                _received_at,
                _processed_at,
                stored_sequence,
                stored_state,
                accepted_flag,
                integrity_state,
                raw_hash,
                raw_json,
            ) = row
            latest_kind = event_kind
            accepted_flag_valid = accepted_flag in (0, 1)
            if not accepted_flag_valid:
                sequence_metadata_valid = False

            try:
                digest = hashlib.sha256(raw_json.encode("utf-8")).hexdigest()
                if digest != raw_hash:
                    journal_hash_valid = False
                payload = json.loads(raw_json)
                if not isinstance(payload, dict):
                    raise ValueError("raw payload must be an object")
            except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
                journal_hash_valid = False
                sequence_metadata_valid = False
                sequence_state = "RESNAPSHOT_REQUIRED"
                continue

            if event_kind == "STREAM_RESET":
                if (
                    payload.get("event") != "STREAM_RESET"
                    or stored_sequence is not None
                    or integrity_state != "BLOCKED"
                ):
                    sequence_metadata_valid = False
                sequence_state = "WAITING_FOR_SNAPSHOT"
                last_sequence = None
                expected_accepted = False
            elif event_kind in {"SNAPSHOT", "BYBIT_DELTA"}:
                data = payload.get("data")
                raw_update_id = _nonnegative_int(data.get("u")) if isinstance(data, dict) else None
                raw_cts = _nonnegative_int(payload.get("cts"))
                message_type = payload.get("type")
                expected_type = "snapshot" if event_kind == "SNAPSHOT" else "delta"
                payload_valid = (
                    message_type == expected_type
                    and isinstance(data, dict)
                    and data.get("s") == instrument
                    and raw_update_id is not None
                    and stored_sequence == raw_update_id
                    and raw_cts is not None
                )
                if not payload_valid:
                    sequence_metadata_valid = False
                    sequence_state = "RESNAPSHOT_REQUIRED"
                    expected_accepted = False
                elif event_kind == "SNAPSHOT":
                    expected_accepted = integrity_state == "PASS"
                    if expected_accepted:
                        sequence_state = "SYNCHRONIZED"
                        last_sequence = raw_update_id
                        accepted_row = row
                    else:
                        sequence_state = "WAITING_FOR_SNAPSHOT"
                        last_sequence = None
                elif bool(accepted_flag):
                    expected_accepted = (
                        integrity_state == "PASS"
                        and sequence_state == "SYNCHRONIZED"
                        and last_sequence is not None
                        and raw_update_id == last_sequence + 1
                        and raw_update_id != 1
                    )
                    if expected_accepted:
                        last_sequence = raw_update_id
                        accepted_row = row
                    else:
                        sequence_metadata_valid = False
                        sequence_state = "RESNAPSHOT_REQUIRED"
                else:
                    expected_accepted = False
                    if integrity_state != "BLOCKED":
                        sequence_metadata_valid = False
                    if raw_update_id == 1:
                        sequence_state = "RESNAPSHOT_REQUIRED"
                    elif (
                        sequence_state == "SYNCHRONIZED"
                        and last_sequence is not None
                        and raw_update_id <= last_sequence
                    ):
                        # Duplicate/stale messages are retained but do not alter the book.
                        pass
                    else:
                        sequence_state = "RESNAPSHOT_REQUIRED"
            else:
                sequence_metadata_valid = False
                sequence_state = "RESNAPSHOT_REQUIRED"
                expected_accepted = False

            if (
                not accepted_flag_valid
                or bool(accepted_flag) != expected_accepted
                or stored_state != sequence_state
            ):
                sequence_metadata_valid = False

        if event_count == 0:
            reasons.append("no order-book events exist after the latest stream-reset boundary")
    except sqlite3.Error as exc:
        return OrderBookGateResult(
            state="BLOCKED",
            pit_eligible=False,
            source=source,
            instrument=instrument,
            sequence_state="UNAVAILABLE",
            last_sequence=None,
            last_event_kind=None,
            last_event_at=None,
            event_age_seconds=None,
            journal_hash_valid=False,
            clock_authority_allowed=clock_allowed,
            reasons=tuple(reasons + [f"order-book journal read failed: {type(exc).__name__}"]),
        )
    finally:
        db.close()

    if not journal_hash_valid:
        reasons.append("order-book journal contains a raw payload hash mismatch")
    if not sequence_metadata_valid:
        reasons.append("order-book journal sequence metadata does not match replayed raw events")
    if sequence_state != "SYNCHRONIZED":
        reasons.append(f"order-book sequence state is {sequence_state}, not SYNCHRONIZED")

    if accepted_row is None:
        reasons.append("no accepted and integrity-passing snapshot/delta exists")
        event_at = None
        age = None
        event_kind = None
    else:
        (
            event_kind,
            observed_at,
            received_at,
            processed_at,
            _event_sequence,
            _stored_state,
            _accepted,
            _integrity,
            _raw_hash,
            _raw_json,
        ) = accepted_row
        try:
            event_time = datetime.fromisoformat(observed_at)
            receive_time = datetime.fromisoformat(received_at)
            process_time = datetime.fromisoformat(processed_at)
            raw_payload = json.loads(_raw_json)
            raw_event_ms = _nonnegative_int(raw_payload.get("cts"))
            if any(
                value.tzinfo is None or value.utcoffset() is None
                for value in (event_time, receive_time, process_time)
            ):
                raise ValueError("timestamps must be timezone-aware")
            if raw_event_ms is None or abs(event_time.timestamp() * 1000 - raw_event_ms) > 1:
                reasons.append("stored event timestamp does not match raw exchange cts")
            age = (current - event_time).total_seconds()
            if age < -5:
                reasons.append("latest accepted order-book event is in the future")
            elif age > max_event_age_seconds:
                reasons.append("latest accepted order-book event is stale")
            if receive_time > process_time:
                reasons.append("order-book receive/process timestamp order is invalid")
            event_at = event_time.isoformat()
        except (TypeError, ValueError):
            age = None
            event_at = observed_at
            reasons.append("latest accepted order-book timestamps are invalid")

    if latest_kind == "STREAM_RESET":
        reasons.append("latest journal event is a stream reset")
    pit_eligible = (
        not reasons
        and sequence_state == "SYNCHRONIZED"
        and journal_hash_valid
        and sequence_metadata_valid
    )
    return OrderBookGateResult(
        state="PASS" if pit_eligible else "BLOCKED",
        pit_eligible=pit_eligible,
        source=source,
        instrument=instrument,
        sequence_state=sequence_state,
        last_sequence=last_sequence,
        last_event_kind=event_kind,
        last_event_at=event_at,
        event_age_seconds=round(age, 3) if age is not None else None,
        journal_hash_valid=journal_hash_valid,
        clock_authority_allowed=clock_allowed,
        reasons=tuple(reasons),
    )
