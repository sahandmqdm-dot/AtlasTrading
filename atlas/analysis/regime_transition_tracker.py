"""Stateful regime transition tracker with hysteresis and duplicate-bar protection.

Research-only. Does not alter signal weights or execution decisions.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional


VALID_REGIMES = {"TREND", "RANGE", "HIGH_VOLATILITY", "BREAKOUT", "TRANSITION"}


def _utc_timestamp(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("timestamp must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class RegimeTransitionReport:
    current_regime: str
    candidate_regime: Optional[str]
    candidate_count: int
    required_confirmations: int
    changed: bool
    accepted: bool
    duplicate_timestamp: bool
    stale_timestamp: bool
    timestamp_utc: Optional[str]
    reason: str
    advisory_only: bool = True

    def to_dict(self):
        from dataclasses import asdict
        return asdict(self)


class RegimeTransitionTracker:
    """Hysteresis state machine; callers should feed one report per closed candle."""

    def __init__(self, initial_regime: str = "TRANSITION", required_confirmations: int = 3,
                 min_confidence: float = 0.50, max_gap_seconds: float = 3600.0):
        if initial_regime not in VALID_REGIMES:
            raise ValueError("invalid initial regime")
        if isinstance(required_confirmations, bool) or not isinstance(required_confirmations, int) or required_confirmations < 1:
            raise ValueError("required_confirmations must be positive integer")
        if not 0 <= min_confidence <= 1:
            raise ValueError("min_confidence must be in [0,1]")
        if max_gap_seconds <= 0:
            raise ValueError("max_gap_seconds must be positive")
        self.current_regime = initial_regime
        self.required_confirmations = required_confirmations
        self.min_confidence = min_confidence
        self.max_gap_seconds = float(max_gap_seconds)
        self._candidate = None
        self._count = 0
        self._last_timestamp = None

    @property
    def candidate_regime(self):
        return self._candidate

    @property
    def candidate_count(self):
        return self._count

    def update(self, report, timestamp: datetime) -> RegimeTransitionReport:
        ts = _utc_timestamp(timestamp)
        regime = getattr(report, "regime", None)
        confidence = getattr(report, "confidence", None)
        if regime not in VALID_REGIMES or isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
            raise ValueError("invalid regime report")
        iso = ts.isoformat()
        if self._last_timestamp is not None:
            delta = (ts - self._last_timestamp).total_seconds()
            if delta == 0:
                return self._report(False, False, True, False, iso, "duplicate timestamp ignored")
            if delta < 0:
                return self._report(False, False, False, True, iso, "out-of-order timestamp ignored")
            if delta > self.max_gap_seconds:
                self._candidate, self._count = None, 0
                self._last_timestamp = ts
                if confidence >= self.min_confidence and regime != self.current_regime and regime != "TRANSITION":
                    self._candidate, self._count = regime, 1
                return self._report(False, False, False, False, iso, "gap reset candidate; fresh confirmation required")
        self._last_timestamp = ts
        if confidence < self.min_confidence or regime == "TRANSITION":
            self._candidate, self._count = None, 0
            return self._report(False, True, False, False, iso, "low-confidence/transition report resets candidate")
        if regime == self.current_regime:
            self._candidate, self._count = None, 0
            return self._report(False, True, False, False, iso, "current regime reaffirmed")
        if regime != self._candidate:
            self._candidate, self._count = regime, 1
        else:
            self._count += 1
        if self._count >= self.required_confirmations:
            previous = self.current_regime
            self.current_regime = regime
            self._candidate, self._count = None, 0
            return self._report(True, True, False, False, iso, f"confirmed transition {previous}->{regime}")
        return self._report(False, True, False, False, iso, "candidate awaiting confirmation")

    def _report(self, accepted, valid, duplicate, stale, iso, reason):
        return RegimeTransitionReport(self.current_regime, self._candidate, self._count,
                                     self.required_confirmations, accepted, valid, duplicate,
                                     stale, iso, reason)
