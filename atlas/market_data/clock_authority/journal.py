"""Append-only SHA-256 hash-chained clock authority event journal."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(previous, payload):
    return hashlib.sha256((previous + ":" + payload).encode("utf-8")).hexdigest()


class ClockAuthorityJournal:
    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=10)
        self.db.execute("PRAGMA busy_timeout=10000")
        if self.path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS clock_authority_events(
          sequence INTEGER PRIMARY KEY AUTOINCREMENT,
          event_id TEXT NOT NULL UNIQUE,
          event_json TEXT NOT NULL,
          previous_hash TEXT NOT NULL,
          event_hash TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS clock_authority_no_update
        BEFORE UPDATE ON clock_authority_events
        BEGIN SELECT RAISE(ABORT, 'clock authority journal is append-only'); END;
        CREATE TRIGGER IF NOT EXISTS clock_authority_no_delete
        BEFORE DELETE ON clock_authority_events
        BEGIN SELECT RAISE(ABORT, 'clock authority journal is append-only'); END;
        """)
        self.db.commit()

    def verify(self):
        previous, count = "", 0
        for seq, event_id, payload, prev, digest in self.db.execute(
            "SELECT sequence,event_id,event_json,previous_hash,event_hash "
            "FROM clock_authority_events ORDER BY sequence"
        ):
            count += 1
            try:
                parsed = json.loads(payload)
                valid = (_canonical(parsed) == payload and prev == previous
                         and hashlib.sha256(payload.encode()).hexdigest() == event_id
                         and _hash(previous, payload) == digest)
            except (ValueError, TypeError):
                valid = False
            if not valid:
                return False, count, seq
            previous = digest
        return True, count, None

    def append(self, event):
        payload = _canonical(event)
        event_id = hashlib.sha256(payload.encode()).hexdigest()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            ok, _, broken = self.verify()
            if not ok:
                raise ValueError(f"clock journal integrity failure at sequence {broken}")
            old = self.db.execute(
                "SELECT 1 FROM clock_authority_events WHERE event_id=?", (event_id,)
            ).fetchone()
            if old:
                self.db.commit()
                return False
            row = self.db.execute(
                "SELECT event_hash FROM clock_authority_events ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            previous = row[0] if row else ""
            self.db.execute(
                "INSERT INTO clock_authority_events(event_id,event_json,previous_hash,event_hash) "
                "VALUES(?,?,?,?)", (event_id, payload, previous, _hash(previous, payload))
            )
            self.db.commit()
            return True
        except Exception:
            self.db.rollback()
            raise

    def close(self):
        self.db.close()


def read_latest_cycle(path):
    """Read the latest authority cycle from an existing journal without creating it."""
    target = Path(path)
    if not target.is_file():
        return {"status": "NOT_INITIALIZED", "journal_integrity": "NOT_INITIALIZED",
                "records": 0, "cycle": None}
    uri = target.resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=5)
    try:
        previous, count, latest, previous_cycle = "", 0, None, None
        pending_observations, latest_observations = [], []
        recent_cycles = []
        rows = db.execute(
            "SELECT sequence,event_id,event_json,previous_hash,event_hash "
            "FROM clock_authority_events ORDER BY sequence"
        )
        for seq, event_id, payload, prev, digest in rows:
            count += 1
            try:
                parsed = json.loads(payload)
                valid = (_canonical(parsed) == payload and prev == previous
                         and hashlib.sha256(payload.encode()).hexdigest() == event_id
                         and _hash(previous, payload) == digest)
            except (ValueError, TypeError):
                valid = False
            if not valid:
                return {"status": "UNAVAILABLE", "journal_integrity": "BROKEN",
                        "records": count, "broken_sequence": seq, "cycle": None}
            previous = digest
            if parsed.get("type") == "OBSERVATION":
                pending_observations.append(parsed)
            elif parsed.get("type") == "AUTHORITY_CYCLE":
                previous_cycle = latest
                latest = parsed
                latest_observations = pending_observations
                recent_cycles.append({"cycle": parsed, "observations": pending_observations})
                recent_cycles = recent_cycles[-3:]
                pending_observations = []
        return {"status": "AVAILABLE" if latest else "NO_CYCLE",
                "journal_integrity": "VALID", "records": count, "cycle": latest,
                "previous_cycle": previous_cycle,
                "observations": latest_observations,
                "recent_cycles": recent_cycles}
    finally:
        db.close()
