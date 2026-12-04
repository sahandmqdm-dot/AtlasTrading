"""Persistent fail-closed paper-entry kill switch backed by SQLite audit state."""

from __future__ import annotations

import json
import sqlite3
import os
from contextlib import contextmanager
if os.name == "nt":
    import msvcrt
else:
    import fcntl
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator

from atlas.execution_state_store import RESET_PHRASE, SQLiteExecutionStateStore


@dataclass(frozen=True, slots=True)
class KillSwitchState:
    tripped: bool
    reason: str
    changed_at: datetime | None


class PersistentKillSwitch:
    """Cross-process persistent latch; unreadable state always fails closed."""

    def __init__(self, path: str | Path = "runtime/kill_switch.sqlite3") -> None:
        self.path = Path(path).expanduser().resolve()
        self._store: SQLiteExecutionStateStore | None = None
        self._initialization_error: str | None = None
        legacy_path = (
            self.path.with_name("kill_switch.json")
            if self.path.name == "kill_switch.sqlite3"
            else None
        )
        legacy_payload: dict[str, object] | None = None
        if not self.path.exists() and legacy_path is not None and legacy_path.exists():
            try:
                payload = json.loads(legacy_path.read_text(encoding="utf-8"))
                if not isinstance(payload, dict) or not isinstance(payload.get("tripped"), bool):
                    raise ValueError("invalid legacy kill-switch payload")
                legacy_payload = payload
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                legacy_payload = {
                    "tripped": True,
                    "reason": "Legacy kill-switch state unreadable; fail-closed migration.",
                }
        try:
            self._store = SQLiteExecutionStateStore(self.path)
            if legacy_payload and legacy_payload.get("tripped") is True:
                reason = legacy_payload.get("reason")
                with self._exclusive_lock():
                    self._store.emergency_stop(
                        actor="legacy-state-migration",
                        reason=reason.strip() if isinstance(reason, str) and reason.strip()
                        else "Migrated emergency stop",
                    )
        except (sqlite3.DatabaseError, OSError, RuntimeError) as exc:
            self._initialization_error = str(exc)

    @contextmanager
    def _exclusive_lock(self) -> Iterator[None]:
        """Cross-process lock shared by entry authorization and stop/reset writes."""
        lock_path = self.path.with_name(self.path.name + ".entry.lock")
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            with lock_path.open("a+b") as lock_file:
                if os.name == "posix":
                    os.chmod(lock_path, 0o600)
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                    try:
                        yield
                    finally:
                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                else:
                    lock_file.seek(0)
                    if lock_file.read(1) == b"":
                        lock_file.write(b"0")
                        lock_file.flush()
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
                    try:
                        yield
                    finally:
                        lock_file.seek(0)
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError as exc:
            raise RuntimeError("Kill-switch interprocess lock unavailable; fail-closed.") from exc

    @contextmanager
    def entry_guard(self) -> Iterator[KillSwitchState]:
        """Serialize the final kill-switch check and paper-ledger entry with stop/reset.

        Caller must keep this context open until the paper entry transaction commits.
        State-read failures are represented as tripped; lock-acquisition failures raise
        and must be treated by every caller as a hard entry denial.
        """
        with self._exclusive_lock():
            yield self.state()

    def _require_store(self) -> SQLiteExecutionStateStore:
        if self._store is None:
            raise RuntimeError(
                "Kill-switch database is unreadable; fail-closed until repaired."
            ) from None
        return self._store

    def state(self) -> KillSwitchState:
        if self._store is None:
            return KillSwitchState(
                True,
                "Kill-switch database unreadable; fail-closed until repaired.",
                None,
            )
        try:
            snapshot = self._store.snapshot()
            events = self._store.audit_events(limit=1000)
        except (sqlite3.DatabaseError, OSError, RuntimeError):
            return KillSwitchState(
                True,
                "Kill-switch database unreadable; fail-closed until repaired.",
                None,
            )
        if snapshot.kill_switch_latched:
            trip_event = next(
                (event for event in events if event["action"] == "EMERGENCY_STOP"),
                None,
            )
            reason = "Emergency stop is latched."
            changed_at = datetime.fromisoformat(snapshot.updated_at)
            if trip_event is not None:
                try:
                    metadata = json.loads(str(trip_event["metadata_json"]))
                    if isinstance(metadata.get("reason"), str):
                        reason = metadata["reason"]
                    changed_at = datetime.fromisoformat(str(trip_event["occurred_at"]))
                except (ValueError, TypeError, AttributeError):
                    pass
            return KillSwitchState(True, reason, changed_at)

        latest = events[0] if events else None
        if latest and latest["action"] == "KILL_SWITCH_RESET":
            return KillSwitchState(
                False,
                "Manually reset by explicit operator confirmation",
                datetime.fromisoformat(str(latest["occurred_at"])),
            )
        return KillSwitchState(False, "", None)

    def is_tripped(self) -> bool:
        return self.state().tripped

    def trip(self, reason: str = "Manual emergency stop") -> KillSwitchState:
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Kill-switch reason must be a non-empty string")
        with self._exclusive_lock():
            self._require_store().emergency_stop(
                actor="paper-execution-control", reason=reason.strip()
            )
            return self.state()

    def reset(self, *, confirmed: bool = False) -> KillSwitchState:
        if confirmed is not True:
            raise PermissionError("Explicit confirmation is required to reset kill switch")
        with self._exclusive_lock():
            self._require_store().reset_kill_switch(
                actor="paper-execution-control", confirmation=RESET_PHRASE
            )
            return self.state()
