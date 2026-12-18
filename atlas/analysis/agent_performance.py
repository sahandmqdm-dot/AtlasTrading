"""Out-of-sample specialist performance diagnostics. No execution authority."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from math import sqrt


@dataclass(frozen=True, slots=True)
class AgentObservation:
    agent: str
    predicted_side: str
    realized_side: str
    regime: str
    evaluated_at: str

    @property
    def correct(self) -> bool:
        return self.predicted_side == self.realized_side


@dataclass(frozen=True, slots=True)
class AgentPerformance:
    agent: str
    samples: int
    correct: int
    accuracy: float
    lower_confidence_bound: float
    research_weight: float
    eligible_for_weighting: bool


@dataclass(frozen=True, slots=True)
class AgentPerformanceMatrix:
    rows: tuple[AgentPerformance, ...]
    total_observations: int
    minimum_samples: int
    regime_rows: tuple[AgentPerformance, ...] = ()
    scope: str = "out-of-sample research diagnostics only; weights are not applied to decisions"


def _summarize(agent: str, outcomes: list[bool], minimum_samples: int) -> AgentPerformance:
    n = len(outcomes)
    wins = sum(outcomes)
    accuracy = wins / n
    z = 1.96
    denominator = 1 + z * z / n
    center = accuracy + z * z / (2 * n)
    margin = sqrt((accuracy * (1 - accuracy) + z * z / (4 * n)) / n)
    lower = max(0.0, (center - margin) / denominator)
    eligible = n >= minimum_samples
    weight = min(1.25, max(0.75, 0.75 + 0.5 * lower)) if eligible else 1.0
    return AgentPerformance(
        agent, n, wins, round(accuracy, 4), round(lower, 4), round(weight, 4), eligible
    )


def build_agent_performance_matrix(
    observations: Iterable[AgentObservation],
    *,
    minimum_samples: int = 30,
) -> AgentPerformanceMatrix:
    """Summarize per-agent and per-regime accuracy using a Wilson lower bound."""
    if (
        isinstance(minimum_samples, bool)
        or not isinstance(minimum_samples, int)
        or minimum_samples < 1
    ):
        raise ValueError("minimum_samples must be a positive integer")
    grouped: dict[str, list[bool]] = {}
    by_regime: dict[tuple[str, str], list[bool]] = {}
    total = 0
    for item in observations:
        if not isinstance(item, AgentObservation):
            raise ValueError("observations must contain AgentObservation records")
        if (
            not isinstance(item.agent, str)
            or not item.agent.strip()
            or item.predicted_side not in {"LONG", "SHORT"}
            or item.realized_side not in {"LONG", "SHORT"}
            or not isinstance(item.regime, str)
            or not item.regime.strip()
            or not isinstance(item.evaluated_at, str)
            or not item.evaluated_at.strip()
        ):
            raise ValueError("invalid or incomplete agent observation")
        grouped.setdefault(item.agent, []).append(item.correct)
        by_regime.setdefault((item.agent, item.regime), []).append(item.correct)
        total += 1
    rows = tuple(
        _summarize(name, values, minimum_samples) for name, values in sorted(grouped.items())
    )
    regime_rows = tuple(
        _summarize(f"{agent} [{regime}]", values, minimum_samples)
        for (agent, regime), values in sorted(by_regime.items())
    )
    return AgentPerformanceMatrix(rows, total, minimum_samples, regime_rows)
