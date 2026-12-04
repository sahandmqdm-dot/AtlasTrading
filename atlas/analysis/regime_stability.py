"""Rolling regime stability monitor. Diagnostics only; no trading authority."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable


@dataclass(frozen=True, slots=True)
class RegimeObservation:
    regime: str
    confidence: float
    timestamp: datetime


@dataclass(frozen=True, slots=True)
class RegimeStabilityReport:
    observations: int
    dominant_regime: str
    dominant_share: float
    transition_count: int
    transition_rate: float
    mean_confidence: float
    stability_score: float
    status: str
    advisory_only: bool = True


def evaluate_regime_stability(observations: Iterable[RegimeObservation], *, minimum_observations: int = 5) -> RegimeStabilityReport:
    if isinstance(minimum_observations, bool) or not isinstance(minimum_observations, int) or minimum_observations < 2:
        raise ValueError("minimum_observations must be integer >= 2")
    items = list(observations)
    if not items:
        return RegimeStabilityReport(0, "UNKNOWN", 0.0, 0, 0.0, 0.0, 0.0, "INSUFFICIENT_DATA")
    valid_regimes = {"TREND", "RANGE", "HIGH_VOLATILITY", "BREAKOUT", "TRANSITION"}
    previous = None
    counts = {}
    confs = []
    transitions = 0
    last_ts = None
    for item in items:
        if not isinstance(item, RegimeObservation) or item.regime not in valid_regimes:
            raise ValueError("invalid regime observation")
        if isinstance(item.confidence, bool) or not isinstance(item.confidence, (int, float)) or not 0 <= item.confidence <= 1:
            raise ValueError("confidence must be in [0,1]")
        ts = item.timestamp
        if not isinstance(ts, datetime) or ts.tzinfo is None or ts.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")
        ts = ts.astimezone(timezone.utc)
        if last_ts is not None and ts <= last_ts:
            raise ValueError("timestamps must be strictly increasing and unique")
        last_ts = ts
        counts[item.regime] = counts.get(item.regime, 0) + 1
        confs.append(float(item.confidence))
        if previous is not None and item.regime != previous:
            transitions += 1
        previous = item.regime
    dominant = max(counts, key=counts.get)
    share = counts[dominant] / len(items)
    transition_rate = transitions / max(1, len(items) - 1)
    mean_conf = sum(confs) / len(confs)
    score = max(0.0, min(1.0, share * mean_conf * (1 - transition_rate)))
    status = "INSUFFICIENT_DATA" if len(items) < minimum_observations else "STABLE" if score >= 0.70 else "MIXED" if score >= 0.45 else "UNSTABLE"
    return RegimeStabilityReport(len(items), dominant, round(share, 4), transitions, round(transition_rate, 4), round(mean_conf, 4), round(score, 4), status)
