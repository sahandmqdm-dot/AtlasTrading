"""Central signal fan-out to independent bot profiles; research/paper routing only.

This module deliberately contains no exchange client, order, or execution API.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from math import isfinite
import re
from collections import OrderedDict


class Direction(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"
    HOLD = "HOLD"


@dataclass(frozen=True, slots=True)
class BotProfile:
    bot_id: str
    strategy: str
    symbols: tuple[str, ...]
    timeframes: tuple[str, ...]
    min_confidence: float = 0.65
    enabled: bool = False
    allowed_directions: tuple[Direction, ...] = (Direction.LONG, Direction.SHORT)
    # Optional for legacy profiles; missing versions remain ineligible for capital advice.
    strategy_version: str | None = None

    def __post_init__(self):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{2,40}", self.bot_id):
            raise ValueError("bot_id must be 2-40 safe identifier characters")
        if not isinstance(self.strategy, str) or not self.strategy.strip():
            raise ValueError("strategy is required")
        if self.strategy_version is not None:
            if (not isinstance(self.strategy_version, str)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", self.strategy_version)):
                raise ValueError("strategy_version must be a safe immutable version identifier")
        if not self.symbols or any(not re.fullmatch(r"[A-Z0-9]{3,20}", s) for s in self.symbols):
            raise ValueError("symbols must be non-empty uppercase symbol codes")
        if not self.timeframes or any(not tf.strip() for tf in self.timeframes):
            raise ValueError("timeframes must be non-empty")
        if isinstance(self.min_confidence, bool) or not isfinite(self.min_confidence) or not 0 <= self.min_confidence <= 1:
            raise ValueError("min_confidence must be in [0, 1]")
        if not self.allowed_directions or any(d not in (Direction.LONG, Direction.SHORT) for d in self.allowed_directions):
            raise ValueError("allowed directions must be LONG/SHORT only")


@dataclass(frozen=True, slots=True)
class CentralSignal:
    signal_id: str
    symbol: str
    timeframe: str
    direction: Direction
    confidence: float
    timestamp: datetime
    source: str
    risk_approved: bool

    def __post_init__(self):
        if not self.signal_id.strip() or not self.source.strip():
            raise ValueError("signal_id and source are required")
        if not re.fullmatch(r"[A-Z0-9]{3,20}", self.symbol):
            raise ValueError("symbol must be uppercase normalized code")
        if not self.timeframe.strip():
            raise ValueError("timeframe is required")
        if isinstance(self.confidence, bool) or not isfinite(self.confidence) or not 0 <= self.confidence <= 1:
            raise ValueError("confidence must be in [0, 1]")
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            raise ValueError("signal timestamp must be timezone-aware")


@dataclass(frozen=True, slots=True)
class BotSignalDelivery:
    bot_id: str
    signal_id: str
    status: str
    reason: str


class CentralSignalRouter:
    """Fan-out signals to opted-in bot profiles with per-bot idempotency."""
    def __init__(self, *, max_signal_age_seconds: int = 90, max_dedup_entries: int = 10000):
        if max_signal_age_seconds <= 0:
            raise ValueError("max signal age must be positive")
        if isinstance(max_dedup_entries, bool) or not isinstance(max_dedup_entries, int) or max_dedup_entries < 1:
            raise ValueError("max_dedup_entries must be a positive integer")
        self.max_signal_age_seconds = max_signal_age_seconds
        self.max_dedup_entries = max_dedup_entries
        self._profiles: dict[str, BotProfile] = {}
        self._delivered: OrderedDict[tuple[str, str], None] = OrderedDict()

    def register(self, profile: BotProfile) -> None:
        if profile.bot_id in self._profiles:
            raise ValueError(f"bot already registered: {profile.bot_id}")
        self._profiles[profile.bot_id] = profile

    def set_enabled(self, bot_id: str, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise TypeError("enabled must be a boolean")
        profile = self._profiles.get(bot_id)
        if profile is None:
            raise KeyError(bot_id)
        self._profiles[bot_id] = BotProfile(
            bot_id=profile.bot_id, strategy=profile.strategy, symbols=profile.symbols,
            timeframes=profile.timeframes, min_confidence=profile.min_confidence,
            enabled=enabled, allowed_directions=profile.allowed_directions,
            strategy_version=profile.strategy_version,
        )

    def _remember_delivery(self, key: tuple[str, str]) -> None:
        self._delivered[key] = None
        self._delivered.move_to_end(key)
        while len(self._delivered) > self.max_dedup_entries:
            self._delivered.popitem(last=False)

    def profiles(self) -> tuple[BotProfile, ...]:
        return tuple(self._profiles.values())

    def route(self, signal: CentralSignal, *, now: datetime | None = None) -> tuple[BotSignalDelivery, ...]:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("routing time must be timezone-aware")
        age = (current.astimezone(timezone.utc) - signal.timestamp.astimezone(timezone.utc)).total_seconds()
        global_reason = None
        if signal.direction == Direction.HOLD:
            global_reason = "NON_DIRECTIONAL_SIGNAL"
        elif not signal.risk_approved:
            global_reason = "RISK_GATE_NOT_APPROVED"
        elif age < -5:
            global_reason = "FUTURE_SIGNAL"
        elif age > self.max_signal_age_seconds:
            global_reason = "STALE_SIGNAL"
        deliveries = []
        for profile in self._profiles.values():
            key = (profile.bot_id, signal.signal_id)
            if key in self._delivered:
                deliveries.append(BotSignalDelivery(profile.bot_id, signal.signal_id, "DUPLICATE", "IDEMPOTENCY_KEY_ALREADY_USED"))
                continue
            if global_reason:
                status, reason = "BLOCKED", global_reason
            elif not profile.enabled:
                status, reason = "SKIPPED", "BOT_DISABLED"
            elif signal.symbol not in profile.symbols:
                status, reason = "SKIPPED", "SYMBOL_NOT_ALLOWED"
            elif signal.timeframe not in profile.timeframes:
                status, reason = "SKIPPED", "TIMEFRAME_NOT_ALLOWED"
            elif signal.direction not in profile.allowed_directions:
                status, reason = "SKIPPED", "DIRECTION_NOT_ALLOWED"
            elif signal.confidence < profile.min_confidence:
                status, reason = "SKIPPED", "CONFIDENCE_BELOW_BOT_THRESHOLD"
            else:
                status, reason = "ROUTED_PAPER_SIGNAL", "ELIGIBLE_FOR_PAPER_BOT_ONLY"
            self._remember_delivery(key)
            deliveries.append(BotSignalDelivery(profile.bot_id, signal.signal_id, status, reason))
        return tuple(deliveries)


