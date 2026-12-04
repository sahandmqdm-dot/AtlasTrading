"""Validated, atomic JSON registry for paper/research bot profiles. No execution hooks."""
from __future__ import annotations
import json
import os
import tempfile
from pathlib import Path
from threading import RLock
from typing import Any
from .fleet_router import BotProfile, Direction

class BotRegistry:
    def __init__(self, path: str | Path = "runtime/bot_registry.json"):
        self.path = Path(path)
        self._lock = RLock()
        self._profiles: dict[str, BotProfile] = {}
        if self.path.exists():
            self.load()

    @staticmethod
    def _encode(p: BotProfile) -> dict[str, Any]:
        return {"bot_id": p.bot_id, "strategy": p.strategy, "symbols": list(p.symbols),
                "timeframes": list(p.timeframes), "min_confidence": p.min_confidence,
                "enabled": p.enabled, "allowed_directions": [d.value for d in p.allowed_directions],
                "strategy_version": p.strategy_version}

    @staticmethod
    def _decode(row: dict[str, Any]) -> BotProfile:
        if not isinstance(row, dict):
            raise ValueError("registry profile must be an object")
        allowed = {"bot_id", "strategy", "symbols", "timeframes", "min_confidence", "enabled", "allowed_directions", "strategy_version"}
        if set(row) - allowed:
            raise ValueError("unknown registry profile keys")
        return BotProfile(
            bot_id=row["bot_id"], strategy=row["strategy"],
            symbols=tuple(row["symbols"]), timeframes=tuple(row["timeframes"]),
            min_confidence=row.get("min_confidence", 0.65),
            enabled=row.get("enabled", False),
            allowed_directions=tuple(Direction(x) for x in row.get("allowed_directions", ["LONG", "SHORT"])),
            strategy_version=row.get("strategy_version"),
        )

    def load(self) -> tuple[BotProfile, ...]:
        with self._lock:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                raise ValueError("registry root must be a list")
            profiles = [self._decode(x) for x in raw]
            if len({p.bot_id for p in profiles}) != len(profiles):
                raise ValueError("duplicate bot IDs in registry")
            self._profiles = {p.bot_id: p for p in profiles}
            return tuple(profiles)

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps([self._encode(p) for p in self._profiles.values()], indent=2)
            fd, tmp = tempfile.mkstemp(prefix=".bot-registry-", suffix=".tmp", dir=self.path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    stream.write(payload + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(tmp, self.path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)

    def register(self, profile: BotProfile, *, persist: bool = True) -> None:
        with self._lock:
            if profile.bot_id in self._profiles:
                raise ValueError(f"bot already registered: {profile.bot_id}")
            self._profiles[profile.bot_id] = profile
            if persist:
                try:
                    self.save()
                except Exception:
                    # Keep in-memory state consistent with the durable registry.
                    self._profiles.pop(profile.bot_id, None)
                    raise

    def set_enabled(self, bot_id: str, enabled: bool, *, persist: bool = True) -> BotProfile:
        if type(enabled) is not bool:
            raise TypeError("enabled must be a boolean")
        with self._lock:
            old = self._profiles[bot_id]
            updated = BotProfile(old.bot_id, old.strategy, old.symbols, old.timeframes,
                                old.min_confidence, enabled, old.allowed_directions,
                                old.strategy_version)
            self._profiles[bot_id] = updated
            if persist:
                try:
                    self.save()
                except Exception:
                    self._profiles[bot_id] = old
                    raise
            return updated

    def get(self, bot_id: str) -> BotProfile:
        with self._lock:
            return self._profiles[bot_id]

    def all(self) -> tuple[BotProfile, ...]:
        with self._lock:
            return tuple(self._profiles.values())
