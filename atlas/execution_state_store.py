"""Durable, fail-closed dashboard control state.

This local store is not an authentication system and not a broker. A live request
is recorded for audit but can never arm or submit orders. SQLite BEGIN IMMEDIATE
serializes transitions across processes on one host.
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


RESET_PHRASE = "RESET EMERGENCY STOP"


@dataclass(frozen=True, slots=True)
class ExecutionSnapshot:
    mode: str
    live_requested: bool
    kill_switch_latched: bool
    revision: int
    updated_at: str


class SQLiteExecutionStateStore:
    """Atomic persistent PAPER/HALTED state with append-only audit events."""

    def __init__(self, database_path: str | Path, *, busy_timeout_ms: int = 5000) -> None:
        self.path = Path(database_path)
        if isinstance(busy_timeout_ms, bool) or not isinstance(busy_timeout_ms, int) or busy_timeout_ms < 1:
            raise ValueError("busy_timeout_ms must be a positive integer")
        self.busy_timeout_ms = busy_timeout_ms
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.path, timeout=self.busy_timeout_ms / 1000, isolation_level=None
        )
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat(timespec="microseconds")

    @staticmethod
    def _validate_actor(actor: str) -> str:
        if not isinstance(actor, str) or not actor.strip() or len(actor) > 100:
            raise ValueError("actor must be a non-empty string of at most 100 characters")
        return actor.strip()

    def _initialize(self) -> None:
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS execution_state (
                    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                    mode TEXT NOT NULL CHECK (mode IN ('PAPER', 'HALTED')),
                    live_requested INTEGER NOT NULL CHECK (live_requested IN (0, 1)),
                    kill_switch_latched INTEGER NOT NULL CHECK (kill_switch_latched IN (0, 1)),
                    revision INTEGER NOT NULL CHECK (revision >= 0),
                    updated_at TEXT NOT NULL,
                    CHECK (mode != 'HALTED' OR kill_switch_latched = 1),
                    CHECK (kill_switch_latched = 0 OR live_requested = 0)
                );
                CREATE TABLE IF NOT EXISTS execution_audit (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    occurred_at TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    previous_mode TEXT NOT NULL,
                    next_mode TEXT NOT NULL,
                    live_requested INTEGER NOT NULL,
                    kill_switch_latched INTEGER NOT NULL,
                    revision INTEGER NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS execution_audit_no_update
                BEFORE UPDATE ON execution_audit
                BEGIN SELECT RAISE(ABORT, 'execution audit is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS execution_audit_no_delete
                BEFORE DELETE ON execution_audit
                BEGIN SELECT RAISE(ABORT, 'execution audit is append-only'); END;
                """
            )
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """INSERT OR IGNORE INTO execution_state
                   (singleton_id, mode, live_requested, kill_switch_latched, revision, updated_at)
                   VALUES (1, 'PAPER', 0, 0, 0, ?)""",
                (self._now(),),
            )
            connection.commit()
        if os.name == "posix":
            try:
                self.path.chmod(0o600)
            except OSError:
                pass

    def snapshot(self) -> ExecutionSnapshot:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT mode, live_requested, kill_switch_latched, revision, updated_at "
                "FROM execution_state WHERE singleton_id=1"
            ).fetchone()
        if row is None:
            raise RuntimeError("execution state row is missing")
        return ExecutionSnapshot(
            mode=row["mode"], live_requested=bool(row["live_requested"]),
            kill_switch_latched=bool(row["kill_switch_latched"]),
            revision=int(row["revision"]), updated_at=str(row["updated_at"]),
        )

    def _transition(
        self, *, actor: str, action: str, mode: str, live_requested: bool,
        kill_latched: bool, metadata: dict[str, str] | None = None,
        reject_if_latched: bool = False, require_latched: bool = False,
        preserve_latch: bool = False,
    ) -> ExecutionSnapshot:
        actor = self._validate_actor(actor)
        if mode not in {"PAPER", "HALTED"}:
            raise ValueError("unsupported execution mode")
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            old = connection.execute(
                "SELECT mode, revision, kill_switch_latched FROM execution_state "
                "WHERE singleton_id=1"
            ).fetchone()
            if old is None:
                connection.rollback()
                raise RuntimeError("execution state row is missing")
            was_latched = bool(old["kill_switch_latched"])
            if reject_if_latched and was_latched:
                connection.rollback()
                raise RuntimeError("emergency stop is latched")
            if require_latched and not was_latched:
                connection.rollback()
                raise RuntimeError("emergency stop is not latched")
            final_latched = was_latched if preserve_latch else kill_latched
            final_mode = "HALTED" if final_latched else mode
            final_request = False if final_latched else live_requested
            revision = int(old["revision"]) + 1
            timestamp = self._now()
            connection.execute(
                """UPDATE execution_state
                   SET mode=?, live_requested=?, kill_switch_latched=?,
                       revision=?, updated_at=? WHERE singleton_id=1""",
                (final_mode, int(final_request), int(final_latched), revision, timestamp),
            )
            connection.execute(
                """INSERT INTO execution_audit
                   (occurred_at, actor, action, previous_mode, next_mode,
                    live_requested, kill_switch_latched, revision, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    timestamp, actor, action, old["mode"], final_mode,
                    int(final_request), int(final_latched), revision,
                    json.dumps(metadata or {}, sort_keys=True, separators=(",", ":")),
                ),
            )
            connection.commit()
        return self.snapshot()

    def request_live(self, *, actor: str) -> ExecutionSnapshot:
        """Record operator intent only; mode remains PAPER and no order route exists."""
        return self._transition(
            actor=actor, action="LIVE_REQUESTED", mode="PAPER",
            live_requested=True, kill_latched=False, reject_if_latched=True,
            metadata={"effect": "request_only", "live_execution": "disabled"},
        )

    def disarm(self, *, actor: str) -> ExecutionSnapshot:
        return self._transition(
            actor=actor, action="DISARMED", mode="PAPER",
            live_requested=False, kill_latched=False, preserve_latch=True,
        )

    def emergency_stop(self, *, actor: str, reason: str) -> ExecutionSnapshot:
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 300:
            raise ValueError("reason must be 1-300 characters")
        return self._transition(
            actor=actor, action="EMERGENCY_STOP", mode="HALTED",
            live_requested=False, kill_latched=True,
            metadata={"reason": reason.strip()},
        )

    def reset_kill_switch(self, *, actor: str, confirmation: str) -> ExecutionSnapshot:
        if confirmation != RESET_PHRASE:
            raise RuntimeError("exact emergency-stop reset confirmation is required")
        return self._transition(
            actor=actor, action="KILL_SWITCH_RESET", mode="PAPER",
            live_requested=False, kill_latched=False, require_latched=True,
            metadata={"effect": "paper_only_disarmed"},
        )

    def audit_events(self, *, limit: int = 100) -> list[dict[str, object]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT * FROM execution_audit ORDER BY event_id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]
