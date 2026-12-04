"""Sequential forward-outcome specialist diagnostics. No execution authority."""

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
    long_recall: float | None = None
    short_recall: float | None = None
    balanced_accuracy: float | None = None
    shrunken_accuracy: float | None = None


@dataclass(frozen=True, slots=True)
class AgentPerformanceMatrix:
    rows: tuple[AgentPerformance, ...]
    total_observations: int
    minimum_samples: int
    regime_rows: tuple[AgentPerformance, ...] = ()
    scope: str = "forward-outcome historical diagnostics, not a held-out OOS test; weights are not applied to decisions"


def _summarize(agent: str, observations: list[AgentObservation], minimum_samples: int) -> AgentPerformance:
    outcomes = [item.correct for item in observations]
    n = len(outcomes)
    wins = sum(outcomes)
    actual_long = [item for item in observations if item.realized_side == "LONG"]
    actual_short = [item for item in observations if item.realized_side == "SHORT"]
    long_recall = (sum(item.predicted_side == "LONG" for item in actual_long) / len(actual_long)) if actual_long else None
    short_recall = (sum(item.predicted_side == "SHORT" for item in actual_short) / len(actual_short)) if actual_short else None
    balanced_accuracy = ((long_recall + short_recall) / 2) if long_recall is not None and short_recall is not None else None
    accuracy = wins / n
    z = 1.96
    denominator = 1 + z * z / n
    center = accuracy + z * z / (2 * n)
    margin = sqrt((accuracy * (1 - accuracy) + z * z / (4 * n)) / n)
    lower = max(0.0, (center - margin) / denominator)
    eligible = n >= minimum_samples
    # When both directions are represented, use balanced accuracy rather than
    # overall accuracy so a majority-class bias cannot inflate research weight.
    raw_basis = balanced_accuracy if balanced_accuracy is not None else accuracy
    raw_basis = max(0.0, min(1.0, raw_basis))
    # Empirical-Bayes shrinkage: neutral Beta(10, 10) prior reduces noisy
    # regime/specialist estimates before the conservative Wilson bound is applied.
    prior_strength = 20.0
    shrunken_basis = (raw_basis * n + 10.0) / (n + prior_strength)
    weight_z = 1.96
    effective_n = n + prior_strength
    weight_denominator = 1 + weight_z * weight_z / effective_n
    weight_center = shrunken_basis + weight_z * weight_z / (2 * effective_n)
    weight_margin = sqrt((shrunken_basis * (1 - shrunken_basis) + weight_z * weight_z / (4 * effective_n)) / effective_n)
    weight_lower = max(0.0, (weight_center - weight_margin) / weight_denominator)
    weight = min(1.25, max(0.75, 0.75 + 0.5 * weight_lower)) if eligible else 1.0
    return AgentPerformance(
        agent,
        n,
        wins,
        round(accuracy, 4),
        round(lower, 4),
        round(weight, 4),
        eligible,
        round(long_recall, 4) if long_recall is not None else None,
        round(short_recall, 4) if short_recall is not None else None,
        round(balanced_accuracy, 4) if balanced_accuracy is not None else None,
        round(shrunken_basis, 4),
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
    grouped: dict[str, list[AgentObservation]] = {}
    by_regime: dict[tuple[str, str], list[AgentObservation]] = {}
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
        grouped.setdefault(item.agent, []).append(item)
        by_regime.setdefault((item.agent, item.regime), []).append(item)
        total += 1
    rows = tuple(
        _summarize(name, values, minimum_samples) for name, values in sorted(grouped.items())
    )
    regime_rows = tuple(
        _summarize(f"{agent} [{regime}]", values, minimum_samples)
        for (agent, regime), values in sorted(by_regime.items())
    )
    return AgentPerformanceMatrix(rows, total, minimum_samples, regime_rows)
