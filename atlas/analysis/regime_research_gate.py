"""Advisory research gate for regime quality; never authorizes or blocks live orders."""
from __future__ import annotations
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RegimeResearchGateReport:
    status: str
    reasons: tuple[str, ...]
    research_allowed: bool
    live_execution_authorized: bool = False
    calibrated_probability: bool = False


def evaluate_regime_research_gate(*, raw_regime: str, raw_confidence: float,
        stable_regime: str, candidate_regime: str | None,
        stability_status: str, stability_score: float,
        closed_candles: int, minimum_closed_candles: int = 60,
        min_confidence: float = 0.55, min_stability_score: float = 0.60) -> RegimeResearchGateReport:
    if closed_candles < minimum_closed_candles:
        return RegimeResearchGateReport("INSUFFICIENT_DATA",(f"closed candles below {minimum_closed_candles}",),False)
    reasons=[]
    if raw_regime=="TRANSITION":
        reasons.append("raw regime is transition")
    if stable_regime in {"UNKNOWN","TRANSITION"}:
        reasons.append("no confirmed stable regime")
    if candidate_regime:
        reasons.append("candidate regime awaits confirmation")
    if raw_confidence<min_confidence:
        reasons.append(f"raw confidence below {min_confidence:.2f}")
    if stability_status in {"INSUFFICIENT_DATA","UNSTABLE","MIXED"}:
        reasons.append(f"stability status {stability_status}")
    if stability_score<min_stability_score:
        reasons.append(f"stability score below {min_stability_score:.2f}")
    status="CAUTION" if reasons else "RESEARCH_CLEAR"
    return RegimeResearchGateReport(status,tuple(reasons),status=="RESEARCH_CLEAR")
