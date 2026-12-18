"""Append-only, hash-chained operational clock diagnostic evidence."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _canonical(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(previous_hash: str, payload_json: str) -> str:
    return hashlib.sha256(f"{previous_hash}:{payload_json}".encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ClockHealthSample:
    provider: str
    status: str
    provider_time: str
    local_midpoint: str
    offset_ms: str
    round_trip_ms: str
    uncertainty_ms: str
    recorded_at: str

    def normalized(self) -> dict[str, str]:
        text_fields = asdict(self)
        if any(not isinstance(value, str) or not value.strip() for value in text_fields.values()):
            raise ValueError("clock sample fields must be non-empty strings")
        if self.provider.strip().lower() not in {"okx", "timeapi_io"}:
            raise ValueError("unsupported clock provider")
        if self.status not in {"MEASURED", "HIGH_RTT"}:
            raise ValueError("clock status must be MEASURED or HIGH_RTT")
        for field in ("provider_time", "local_midpoint", "recorded_at"):
            try:
                parsed = datetime.fromisoformat(getattr(self, field).replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"{field} must be ISO-8601") from exc
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError(f"{field} must be timezone-aware")
        numbers = {}
        for field in ("offset_ms", "round_trip_ms", "uncertainty_ms"):
            try:
                value = float(getattr(self, field))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{field} must be numeric") from exc
            if not math.isfinite(value):
                raise ValueError(f"{field} must be finite")
            numbers[field] = value
        if numbers["round_trip_ms"] < 0 or numbers["uncertainty_ms"] < 0:
            raise ValueError("round trip and uncertainty cannot be negative")
        if numbers["uncertainty_ms"] + 0.01 < numbers["round_trip_ms"] / 2:
            raise ValueError("uncertainty cannot be lower than half the measured round trip")
        return {
            **text_fields,
            "provider": self.provider.strip().lower(),
            "provider_time": datetime.fromisoformat(self.provider_time.replace("Z", "+00:00"))
            .astimezone(UTC)
            .isoformat(),
            "local_midpoint": datetime.fromisoformat(self.local_midpoint.replace("Z", "+00:00"))
            .astimezone(UTC)
            .isoformat(),
            "recorded_at": datetime.fromisoformat(self.recorded_at.replace("Z", "+00:00"))
            .astimezone(UTC)
            .isoformat(),
            "offset_ms": f"{numbers['offset_ms']:.3f}",
            "round_trip_ms": f"{numbers['round_trip_ms']:.3f}",
            "uncertainty_ms": f"{numbers['uncertainty_ms']:.3f}",
        }


class ClockHealthStore:
    """Append-only diagnostic journal; measurements never certify PIT eligibility."""

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        if self.database != ":memory:":
            Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.database, timeout=10)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA busy_timeout=10000")
        if self.database != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS clock_health_samples (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                sample_id TEXT NOT NULL UNIQUE,
                payload_json TEXT NOT NULL,
                previous_hash TEXT NOT NULL,
                record_hash TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS clock_health_no_update
            BEFORE UPDATE ON clock_health_samples
            BEGIN SELECT RAISE(ABORT, 'clock health journal is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS clock_health_no_delete
            BEFORE DELETE ON clock_health_samples
            BEGIN SELECT RAISE(ABORT, 'clock health journal is append-only'); END;
        """)
        self._db.commit()

    def verify(self) -> tuple[bool, int, int | None]:
        previous = ""
        rows = self._db.execute("SELECT * FROM clock_health_samples ORDER BY sequence").fetchall()
        for row in rows:
            if row["previous_hash"] != previous:
                return False, len(rows), int(row["sequence"])
            if _digest(previous, row["payload_json"]) != row["record_hash"]:
                return False, len(rows), int(row["sequence"])
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError):
                return False, len(rows), int(row["sequence"])
            if _canonical(payload) != row["payload_json"]:
                return False, len(rows), int(row["sequence"])
            expected_id = hashlib.sha256(row["payload_json"].encode("utf-8")).hexdigest()
            if row["sample_id"] != expected_id:
                return False, len(rows), int(row["sequence"])
            previous = row["record_hash"]
        return True, len(rows), None

    def append(self, sample: ClockHealthSample) -> bool:
        payload_json = _canonical(sample.normalized())
        sample_id = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        self._db.execute("BEGIN IMMEDIATE")
        try:
            valid, _, broken = self.verify()
            if not valid:
                raise ValueError(f"clock journal integrity failure at sequence {broken}")
            existing = self._db.execute(
                "SELECT payload_json FROM clock_health_samples WHERE sample_id=?", (sample_id,)
            ).fetchone()
            if existing is not None:
                self._db.commit()
                return False
            last = self._db.execute(
                "SELECT record_hash FROM clock_health_samples ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            previous = last["record_hash"] if last else ""
            self._db.execute(
                "INSERT INTO clock_health_samples("
                "sample_id,payload_json,previous_hash,record_hash) VALUES(?,?,?,?)",
                (sample_id, payload_json, previous, _digest(previous, payload_json)),
            )
            self._db.commit()
            return True
        except Exception:
            self._db.rollback()
            raise

    def recent(self, limit: int = 100) -> list[dict[str, str]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10000:
            raise ValueError("limit must be between 1 and 10000")
        rows = self._db.execute(
            "SELECT payload_json FROM clock_health_samples ORDER BY sequence DESC LIMIT ?", (limit,)
        ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]

    def close(self) -> None:
        self._db.close()
