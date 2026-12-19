"""Durable order-book event journal and provider-neutral sequence recovery state."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from atlas.market_data.order_book_integrity import audit_order_book_snapshot


def _sequence(value: int | None, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a non-negative integer")
    return value


@dataclass(frozen=True, slots=True)
class SequenceRecoveryResult:
    state: str
    accepted: bool
    last_sequence: int | None
    reason: str


class OrderBookSequenceRecovery:
    """Track snapshot-anchored prev->current sequence chains.

    Works with providers exposing a previous-sequence pointer (e.g. pu,
    prevSeqId, pseq). It does not assume sequence numbers increment by one.
    """

    def __init__(self) -> None:
        self.state = "WAITING_FOR_SNAPSHOT"
        self.last_sequence: int | None = None
        self.gap_count = 0

    def install_snapshot(self, sequence: int) -> SequenceRecoveryResult:
        anchor = _sequence(sequence, "snapshot sequence")
        self.last_sequence = anchor
        self.state = "SYNCHRONIZED"
        return SequenceRecoveryResult(self.state, True, anchor, "snapshot anchor installed")

    def apply_update(self, *, previous_sequence: int, sequence: int) -> SequenceRecoveryResult:
        previous = _sequence(previous_sequence, "previous sequence")
        current = _sequence(sequence, "current sequence")
        if self.state != "SYNCHRONIZED" or self.last_sequence is None:
            return SequenceRecoveryResult(
                self.state,
                False,
                self.last_sequence,
                "no valid snapshot anchor is installed; a fresh snapshot is required",
            )
        if current <= self.last_sequence:
            if current == self.last_sequence:
                return SequenceRecoveryResult(
                    self.state,
                    False,
                    self.last_sequence,
                    "duplicate update ignored",
                )
            self.state = "RESNAPSHOT_REQUIRED"
            return SequenceRecoveryResult(
                self.state,
                False,
                self.last_sequence,
                "sequence regressed behind current state",
            )
        if previous != self.last_sequence:
            self.gap_count += 1
            self.state = "RESNAPSHOT_REQUIRED"
            return SequenceRecoveryResult(
                self.state,
                False,
                self.last_sequence,
                f"sequence chain gap: previous={previous}, expected={self.last_sequence}",
            )
        self.last_sequence = current
        return SequenceRecoveryResult(self.state, True, current, "sequence chain contiguous")

    def reset(self) -> SequenceRecoveryResult:
        self.state = "WAITING_FOR_SNAPSHOT"
        self.last_sequence = None
        return SequenceRecoveryResult(self.state, False, None, "sequence state reset")


class OrderBookJournal:
    """Append-only SQLite storage for raw snapshots and diff messages."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        db = self._connect()
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute(
                """CREATE TABLE IF NOT EXISTS order_book_events(
                    ingestion_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    instrument TEXT NOT NULL,
                    event_kind TEXT NOT NULL,
                    observed_at TEXT,
                    received_at TEXT NOT NULL,
                    processed_at TEXT NOT NULL,
                    timestamp_precision TEXT,
                    sequence INTEGER,
                    previous_sequence INTEGER,
                    sequence_state TEXT NOT NULL,
                    sequence_accepted INTEGER NOT NULL,
                    integrity_state TEXT NOT NULL,
                    integrity_errors_json TEXT NOT NULL,
                    raw_payload_hash TEXT NOT NULL,
                    raw_payload_json TEXT NOT NULL,
                    ingested_at TEXT NOT NULL
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_order_book_stream "
                "ON order_book_events(source,instrument,received_at)"
            )
            db.executescript(
                """CREATE TRIGGER IF NOT EXISTS order_book_journal_no_update
                   BEFORE UPDATE ON order_book_events
                   BEGIN SELECT RAISE(ABORT, 'order book journal is append-only'); END;
                   CREATE TRIGGER IF NOT EXISTS order_book_journal_no_delete
                   BEFORE DELETE ON order_book_events
                   BEGIN SELECT RAISE(ABORT, 'order book journal is append-only'); END;"""
            )
            db.commit()
        finally:
            db.close()
        self._trackers: dict[tuple[str, str], OrderBookSequenceRecovery] = {}
        self._restore_trackers()

    def _restore_trackers(self) -> None:
        """Rebuild in-memory sequence state from the append-only journal on restart."""
        db = self._connect()
        try:
            rows = db.execute(
                """SELECT source,instrument,event_kind,sequence,previous_sequence,
                          integrity_state,sequence_accepted,sequence_state
                   FROM order_book_events
                   ORDER BY rowid ASC"""
            ).fetchall()
        finally:
            db.close()
        for source, instrument, kind, sequence, previous, integrity, accepted, stored_state in rows:
            key = (source.lower(), instrument.upper())
            tracker = self._trackers.setdefault(key, OrderBookSequenceRecovery())
            if kind == "STREAM_RESET":
                tracker.reset()
            elif kind == "SNAPSHOT":
                if integrity == "PASS" and sequence is not None:
                    tracker.install_snapshot(int(sequence))
                else:
                    tracker.reset()
            elif kind == "DIFF" and sequence is not None and previous is not None:
                try:
                    tracker.apply_update(
                        previous_sequence=int(previous),
                        sequence=int(sequence),
                    )
                except ValueError:
                    tracker.state = "RESNAPSHOT_REQUIRED"
            elif kind == "BYBIT_DELTA" and sequence is not None and accepted:
                if tracker.state != "SYNCHRONIZED" or tracker.last_sequence is None:
                    tracker.state = "RESNAPSHOT_REQUIRED"
                elif int(sequence) != tracker.last_sequence + 1:
                    tracker.state = "RESNAPSHOT_REQUIRED"
                else:
                    tracker.apply_update(
                        previous_sequence=tracker.last_sequence,
                        sequence=int(sequence),
                    )
            elif kind == "BYBIT_DELTA":
                if stored_state == "RESNAPSHOT_REQUIRED":
                    tracker.state = "RESNAPSHOT_REQUIRED"

    def sequence_state(self, source: str, instrument: str) -> SequenceRecoveryResult:
        tracker = self._trackers.get((source.lower(), instrument.upper()))
        if tracker is None:
            return SequenceRecoveryResult(
                "WAITING_FOR_SNAPSHOT",
                False,
                None,
                "no journaled snapshot exists",
            )
        return SequenceRecoveryResult(
            tracker.state,
            tracker.state == "SYNCHRONIZED",
            tracker.last_sequence,
            "restored from journal",
        )

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def _payload(payload: dict[str, Any]) -> tuple[str, str]:
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
        )
        return encoded, hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @staticmethod
    def _id(source, instrument, event_kind, received_at, digest) -> str:
        value = "|".join((source, instrument, event_kind, received_at.isoformat(), digest))
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def _append(
        self,
        *,
        source,
        instrument,
        event_kind,
        observed_at,
        received_at,
        processed_at,
        timestamp_precision,
        sequence,
        previous_sequence,
        recovery,
        integrity_state,
        integrity_errors,
        raw_payload,
    ) -> bool:
        raw_json, digest = self._payload(raw_payload)
        ingestion_id = self._id(source, instrument, event_kind, received_at, digest)
        db = self._connect()
        try:
            cursor = db.execute(
                """INSERT OR IGNORE INTO order_book_events(
                    ingestion_id,source,instrument,event_kind,observed_at,received_at,
                    processed_at,timestamp_precision,sequence,previous_sequence,
                    sequence_state,sequence_accepted,integrity_state,integrity_errors_json,
                    raw_payload_hash,raw_payload_json,ingested_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    ingestion_id,
                    source,
                    instrument,
                    event_kind,
                    observed_at.isoformat() if observed_at else None,
                    received_at.isoformat(),
                    processed_at.isoformat(),
                    timestamp_precision,
                    sequence,
                    previous_sequence,
                    recovery.state,
                    int(recovery.accepted),
                    integrity_state,
                    json.dumps(integrity_errors, ensure_ascii=False),
                    digest,
                    raw_json,
                    datetime.now(UTC).isoformat(),
                ),
            )
            db.commit()
            return bool(cursor.rowcount)
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def record_snapshot(
        self,
        *,
        source: str,
        instrument: str,
        bids,
        asks,
        observed_at: datetime | None,
        received_at: datetime,
        processed_at: datetime,
        timestamp_precision: str | None,
        source_clock: str,
        raw_payload: dict[str, Any],
        sequence: int | None = None,
        max_age_seconds: float = 10.0,
        as_of: datetime | None = None,
    ) -> dict[str, Any]:
        integrity = audit_order_book_snapshot(
            source=source,
            instrument=instrument,
            bids=bids,
            asks=asks,
            observed_at=observed_at,
            received_at=received_at,
            processed_at=processed_at,
            timestamp_precision=timestamp_precision,
            as_of=as_of or datetime.now(UTC),
            max_age_seconds=max_age_seconds,
            source_clock=source_clock,
            snapshot_kind="REST_SNAPSHOT",
        )
        key = (source.lower(), instrument.upper())
        tracker = self._trackers.setdefault(key, OrderBookSequenceRecovery())
        if integrity.pit_eligible and sequence is not None:
            try:
                recovery = tracker.install_snapshot(sequence)
            except ValueError as exc:
                tracker.reset()
                recovery = SequenceRecoveryResult(
                    "WAITING_FOR_SNAPSHOT",
                    False,
                    None,
                    str(exc),
                )
        else:
            recovery = tracker.reset()
        inserted = self._append(
            source=source,
            instrument=instrument,
            event_kind="SNAPSHOT",
            observed_at=observed_at,
            received_at=received_at,
            processed_at=processed_at,
            timestamp_precision=timestamp_precision,
            sequence=sequence,
            previous_sequence=None,
            recovery=recovery,
            integrity_state=integrity.state,
            integrity_errors=integrity.temporal.errors + integrity.level_errors,
            raw_payload=raw_payload,
        )
        return {
            "inserted": inserted,
            "integrity_state": integrity.state,
            "pit_eligible": integrity.pit_eligible,
            "sequence_state": recovery.state,
            "sequence": recovery.last_sequence,
            "errors": list(integrity.temporal.errors + integrity.level_errors),
        }

    def record_diff(
        self,
        *,
        source: str,
        instrument: str,
        sequence: int,
        previous_sequence: int,
        observed_at: datetime | None,
        received_at: datetime,
        processed_at: datetime,
        timestamp_precision: str | None,
        raw_payload: dict[str, Any],
    ) -> dict[str, Any]:
        key = (source.lower(), instrument.upper())
        tracker = self._trackers.setdefault(key, OrderBookSequenceRecovery())
        try:
            recovery = tracker.apply_update(
                previous_sequence=previous_sequence,
                sequence=sequence,
            )
        except ValueError as exc:
            recovery = SequenceRecoveryResult(
                "RESNAPSHOT_REQUIRED",
                False,
                tracker.last_sequence,
                str(exc),
            )
            tracker.state = "RESNAPSHOT_REQUIRED"
        inserted = self._append(
            source=source,
            instrument=instrument,
            event_kind="DIFF",
            observed_at=observed_at,
            received_at=received_at,
            processed_at=processed_at,
            timestamp_precision=timestamp_precision,
            sequence=sequence,
            previous_sequence=previous_sequence,
            recovery=recovery,
            integrity_state="NOT_RECONSTRUCTED",
            integrity_errors=() if recovery.accepted else (recovery.reason,),
            raw_payload=raw_payload,
        )
        return {
            "inserted": inserted,
            "sequence_state": recovery.state,
            "accepted": recovery.accepted,
            "last_sequence": recovery.last_sequence,
            "reason": recovery.reason,
        }

    def invalidate_stream(
        self,
        *,
        source: str,
        instrument: str,
        received_at: datetime,
        reason: str,
    ) -> dict[str, Any]:
        """Persist a connection boundary and invalidate the prior in-memory book."""
        key = (source.lower(), instrument.upper())
        tracker = self._trackers.setdefault(key, OrderBookSequenceRecovery())
        recovery = tracker.reset()
        now = datetime.now(UTC)
        inserted = self._append(
            source=source,
            instrument=instrument,
            event_kind="STREAM_RESET",
            observed_at=None,
            received_at=received_at,
            processed_at=now,
            timestamp_precision=None,
            sequence=None,
            previous_sequence=None,
            recovery=recovery,
            integrity_state="BLOCKED",
            integrity_errors=(reason,),
            raw_payload={"event": "STREAM_RESET", "reason": reason},
        )
        return {"inserted": inserted, "sequence_state": recovery.state, "reason": reason}

    def record_bybit_delta(
        self,
        *,
        source: str,
        instrument: str,
        update_id: int,
        observed_at: datetime,
        received_at: datetime,
        processed_at: datetime,
        timestamp_precision: str,
        raw_payload: dict[str, Any],
        reconstruction_accepted: bool,
        reconstruction_reason: str,
    ) -> dict[str, Any]:
        """Journal Bybit `u` semantics without inventing a provider `pu` pointer."""
        update_id = _sequence(update_id, "Bybit update id")
        key = (source.lower(), instrument.upper())
        tracker = self._trackers.setdefault(key, OrderBookSequenceRecovery())
        previous = tracker.last_sequence
        if tracker.state != "SYNCHRONIZED" or previous is None:
            tracker.state = "RESNAPSHOT_REQUIRED"
            recovery = SequenceRecoveryResult(
                tracker.state,
                False,
                previous,
                "no synchronized snapshot anchor for Bybit update ID",
            )
        elif update_id == 1:
            tracker.state = "RESNAPSHOT_REQUIRED"
            recovery = SequenceRecoveryResult(
                tracker.state,
                False,
                previous,
                "Bybit update ID reset (u=1); fresh snapshot required",
            )
        elif update_id <= previous:
            recovery = SequenceRecoveryResult(
                tracker.state,
                False,
                previous,
                "duplicate or stale Bybit update ignored",
            )
        elif update_id != previous + 1:
            tracker.state = "RESNAPSHOT_REQUIRED"
            tracker.gap_count += 1
            recovery = SequenceRecoveryResult(
                tracker.state,
                False,
                previous,
                f"Bybit update-ID gap: received={update_id}, expected={previous + 1}",
            )
        elif not reconstruction_accepted:
            tracker.state = "RESNAPSHOT_REQUIRED"
            recovery = SequenceRecoveryResult(
                tracker.state,
                False,
                previous,
                f"reconstruction rejected update: {reconstruction_reason}",
            )
        else:
            recovery = tracker.apply_update(
                previous_sequence=previous,
                sequence=update_id,
            )
        inserted = self._append(
            source=source,
            instrument=instrument,
            event_kind="BYBIT_DELTA",
            observed_at=observed_at,
            received_at=received_at,
            processed_at=processed_at,
            timestamp_precision=timestamp_precision,
            sequence=update_id,
            previous_sequence=None,
            recovery=recovery,
            integrity_state="PASS" if recovery.accepted else "BLOCKED",
            integrity_errors=() if recovery.accepted else (recovery.reason,),
            raw_payload=raw_payload,
        )
        return {
            "inserted": inserted,
            "sequence_state": recovery.state,
            "accepted": recovery.accepted,
            "last_sequence": recovery.last_sequence,
            "reason": recovery.reason,
        }

    def count(self) -> int:
        db = self._connect()
        try:
            return int(db.execute("SELECT COUNT(*) FROM order_book_events").fetchone()[0])
        finally:
            db.close()

    def read(self, *, source: str | None = None, instrument: str | None = None, limit: int = 1000):
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100_000:
            raise ValueError("limit must be between 1 and 100000")
        clauses, params = [], []
        if source:
            clauses.append("source=?")
            params.append(source)
        if instrument:
            clauses.append("instrument=?")
            params.append(instrument)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        db = self._connect()
        try:
            cursor = db.execute(
                "SELECT * FROM order_book_events" + where + " ORDER BY rowid ASC LIMIT ?",
                (*params, limit),
            )
            names = [item[0] for item in cursor.description]
            return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
        finally:
            db.close()
