"""Persistent fail-closed kill switch for paper-entry authorization."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock


@dataclass(frozen=True, slots=True)
class KillSwitchState:
    tripped: bool
    reason: str
    changed_at: datetime | None


class PersistentKillSwitch:
    """Atomic local latch; a corrupt state file fails closed."""

    def __init__(self, path: str | Path = "runtime/kill_switch.json") -> None:
        self.path = Path(path)
        self._lock = RLock()

    def state(self) -> KillSwitchState:
        with self._lock:
            if not self.path.exists():
                return KillSwitchState(False, "", None)
            try:
                payload = json.loads(self.path.read_text(encoding="utf-8"))
                tripped = payload["tripped"]
                reason = payload["reason"]
                changed_at_raw = payload["changed_at"]
                if not isinstance(tripped, bool) or not isinstance(reason, str):
                    raise ValueError("invalid kill-switch state types")
                changed_at = (
                    datetime.fromisoformat(changed_at_raw)
                    if isinstance(changed_at_raw, str)
                    else None
                )
                if changed_at is not None and (
                    changed_at.tzinfo is None or changed_at.utcoffset() is None
                ):
                    raise ValueError("kill-switch timestamp must be timezone-aware")
                return KillSwitchState(tripped, reason, changed_at)
            except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
                return KillSwitchState(
                    True, "Kill-switch state unreadable; fail-closed until reset.", None
                )

    def is_tripped(self) -> bool:
        return self.state().tripped

    def trip(self, reason: str = "Manual emergency stop") -> KillSwitchState:
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Kill-switch reason must be a non-empty string")
        return self._write(True, reason.strip())

    def reset(self, *, confirmed: bool = False) -> KillSwitchState:
        if confirmed is not True:
            raise PermissionError("Explicit confirmation is required to reset kill switch")
        return self._write(False, "Manually reset by explicit operator confirmation")

    def _write(self, tripped: bool, reason: str) -> KillSwitchState:
        with self._lock:
            changed_at = datetime.now(UTC)
            payload = {
                "tripped": tripped,
                "reason": reason,
                "changed_at": changed_at.isoformat(),
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(self.path.name + ".tmp")
            try:
                temporary.write_text(
                    json.dumps(payload, ensure_ascii=True, separators=(",", ":")),
                    encoding="utf-8",
                )
                os.replace(temporary, self.path)
            finally:
                if temporary.exists():
                    temporary.unlink()
            return KillSwitchState(tripped, reason, changed_at)
