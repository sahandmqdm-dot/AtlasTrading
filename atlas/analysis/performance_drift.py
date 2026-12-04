"""Conservative, research-only detection of specialist performance deterioration."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from math import sqrt
from typing import Iterable

from atlas.analysis.agent_performance import AgentObservation


@dataclass(frozen=True, slots=True)
class AgentDriftSnapshot:
    agent: str
    baseline_samples: int
    recent_samples: int
    baseline_accuracy: float | None
    recent_accuracy: float | None
    baseline_lower: float | None
    recent_upper: float | None
    accuracy_delta: float | None
    status: str
    reason: str
    research_only: bool = True


def _wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        raise ValueError("sample size must be positive")
    p = successes / n
    d = 1 + z * z / n
    center = (p + z * z / (2 * n)) / d
    margin = z * sqrt((p * (1 - p) / n) + z * z / (4 * n * n)) / d
    return max(0.0, center - margin), min(1.0, center + margin)



def detect_performance_drift(
    observations: Iterable[AgentObservation],
    *,
    window_size: int = 40,
    minimum_samples: int = 30,
    minimum_drop: float = 0.15,
) -> tuple[AgentDriftSnapshot, ...]:
    """Compare a chronological baseline window with the immediately following window.



    A drift alert requires both a minimum absolute drop and non-overlapping
    conservative Wilson intervals. No weights or trading decisions are changed.
    """
    if isinstance(window_size, bool) or not isinstance(window_size, int) or window_size < 2:
        raise ValueError("window_size must be an integer >= 2")
    if isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int) or minimum_samples < 2:
        raise ValueError("minimum_samples must be an integer >= 2")
    if not isinstance(minimum_drop, (int, float)) or isinstance(minimum_drop, bool) or not 0 < minimum_drop <= 1:
        raise ValueError("minimum_drop must be between 0 and 1")

    grouped: dict[str, list[tuple[datetime, bool]]] = defaultdict(list)
    seen_timestamps: dict[str, set[datetime]] = defaultdict(set)
    for item in observations:
        if not isinstance(item, AgentObservation):
            raise ValueError("observations must contain AgentObservation records")
        if not isinstance(item.agent, str) or not item.agent.strip() or item.predicted_side not in {"LONG", "SHORT"} or item.realized_side not in {"LONG", "SHORT"}:
            raise ValueError("invalid agent observation")
        if not isinstance(item.evaluated_at, str) or not item.evaluated_at.strip():
            raise ValueError("observation timestamp is required")
        try:
            timestamp = datetime.fromisoformat(item.evaluated_at.replace("Z", "+00:00"))
            timestamp = timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp.astimezone(UTC)
        except ValueError as exc:
            raise ValueError("evaluated_at must be an ISO-8601 timestamp") from exc
        # A duplicated evaluation timestamp can inflate sample size and narrow
        # confidence intervals without adding independent evidence.
        if timestamp in seen_timestamps[item.agent]:
            raise ValueError("duplicate evaluated_at timestamp for agent")
        seen_timestamps[item.agent].add(timestamp)
        grouped[item.agent].append((timestamp, item.correct))

    reports: list[AgentDriftSnapshot] = []
    n_window = max(window_size, minimum_samples)
    for agent, rows in sorted(grouped.items()):
        rows.sort(key=lambda pair: pair[0])
        baseline = rows[-2 * n_window : -n_window]
        recent = rows[-n_window:]
        if len(baseline) < minimum_samples or len(recent) < minimum_samples:
            reports.append(AgentDriftSnapshot(agent, len(baseline), len(recent), None, None, None, None, None, "insufficient_data", f"Requires at least {minimum_samples} samples in both baseline and recent windows."))
            continue
        baseline_correct = sum(correct for _, correct in baseline)
        recent_correct = sum(correct for _, correct in recent)
        baseline_acc = baseline_correct / len(baseline)
        recent_acc = recent_correct / len(recent)
        baseline_lower, _ = _wilson(baseline_correct, len(baseline))
        _, recent_upper = _wilson(recent_correct, len(recent))
        delta = recent_acc - baseline_acc
        drift = delta <= -minimum_drop and recent_upper < baseline_lower
        reports.append(AgentDriftSnapshot(
            agent, len(baseline), len(recent), round(baseline_acc, 4), round(recent_acc, 4),
            round(baseline_lower, 4), round(recent_upper, 4), round(delta, 4),
            "drift_detected" if drift else "stable_or_unconfirmed",
            "Recent accuracy deterioration exceeds the configured drop and confidence intervals separate." if drift else "No statistically conservative deterioration alert detected; this does not prove stability.",
        ))
    return tuple(reports)
