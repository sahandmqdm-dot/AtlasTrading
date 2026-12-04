"""Per-agent per-regime reliability classification. Research-only; never alters weights."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Iterable
from atlas.analysis.agent_performance import AgentObservation
from atlas.analysis.regime_adaptive_intelligence import evaluate_regime_adaptive_performance, RegimeAdaptiveReport


@dataclass(frozen=True, slots=True)
class AgentRegimeReliabilityRow:
    agent_regime: str
    samples: int
    accuracy: float
    balanced_accuracy: float | None
    wilson_lcb: float
    eligible: bool
    classification: str
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AgentRegimeReliabilityMatrix:
    rows: tuple[AgentRegimeReliabilityRow, ...]
    min_samples: int
    min_wilson_lcb: float
    reliable_count: int
    insufficient_count: int
    warning_count: int
    research_only: bool = True
    automatic_weight_changes: bool = False


def build_agent_regime_reliability_matrix(observations: Iterable[AgentObservation], *,
        min_samples: int = 30, min_wilson_lcb: float = 0.55,
        direction_bias_gap: float = 0.30) -> AgentRegimeReliabilityMatrix:
    if isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 1:
        raise ValueError("min_samples must be positive integer")
    for value in (min_wilson_lcb, direction_bias_gap):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError("thresholds must be in [0,1]")
    summary: RegimeAdaptiveReport = evaluate_regime_adaptive_performance(observations, minimum_samples=min_samples)
    rows=[]
    for item in summary.rows:
        reasons=[]
        if item.samples < min_samples:
            classification="INSUFFICIENT_SAMPLE"
            reasons.append(f"sample count below {min_samples}")
        elif item.lower_confidence_bound < min_wilson_lcb:
            classification="LOW_CONFIDENCE"
            reasons.append(f"Wilson LCB below {min_wilson_lcb:.2f}")
        elif item.balanced_accuracy is None:
            classification="DIRECTION_COVERAGE_MISSING"
            reasons.append("both long and short outcomes are not represented")
        elif item.long_recall is not None and item.short_recall is not None and abs(item.long_recall-item.short_recall)>=direction_bias_gap:
            classification="DIRECTION_BIASED"
            reasons.append("long/short recall gap exceeds threshold")
        else:
            classification="RESEARCH_RELIABLE"
            reasons.append("sample and confidence thresholds met; research label only")
        rows.append(AgentRegimeReliabilityRow(item.agent, item.samples, item.accuracy, item.balanced_accuracy,
                    item.lower_confidence_bound, item.eligible_for_weighting, classification, tuple(reasons)))
    reliable=sum(r.classification=="RESEARCH_RELIABLE" for r in rows)
    insufficient=sum(r.classification=="INSUFFICIENT_SAMPLE" for r in rows)
    warnings=len(rows)-reliable-insufficient
    return AgentRegimeReliabilityMatrix(tuple(rows),min_samples,float(min_wilson_lcb),reliable,insufficient,warnings)
