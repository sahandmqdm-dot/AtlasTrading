"""Unified regime intelligence pipeline for closed-candle data; research-only."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional
import pandas as pd

from atlas.analysis.causal_regime_detector import classify_closed_ohlcv
from atlas.analysis.regime_transition_tracker import RegimeTransitionTracker, RegimeTransitionReport
from atlas.analysis.regime_stability import RegimeObservation, RegimeStabilityReport, evaluate_regime_stability
from atlas.analysis.regime_research_gate import RegimeResearchGateReport, evaluate_regime_research_gate


@dataclass(frozen=True, slots=True)
class RegimeIntelligenceReport:
    raw_regime: str
    raw_confidence: float
    stable_regime: str
    candidate_regime: Optional[str]
    candidate_confirmations: int
    transition_accepted: bool
    stability: RegimeStabilityReport
    tracker: RegimeTransitionReport
    research_gate: RegimeResearchGateReport
    warnings: tuple[str, ...]
    advisory_only: bool = True
    no_trade_recommendation: bool = True


class RegimeIntelligencePipeline:
    """No exchange I/O. Caller supplies closed OHLCV and timestamped detector results."""

    def __init__(self, *, initial_regime: str = "TRANSITION", confirmations: int = 3,
                 min_confidence: float = 0.50, stability_window: int = 20,
                 max_gap_seconds: float = 3600.0):
        if isinstance(stability_window, bool) or not isinstance(stability_window, int) or stability_window < 2:
            raise ValueError("stability_window must be integer >=2")
        self.tracker = RegimeTransitionTracker(initial_regime, confirmations, min_confidence, max_gap_seconds)
        self.stability_window = stability_window
        self.max_gap_seconds = float(max_gap_seconds)
        self._history: list[RegimeObservation] = []
        self._last_input_timestamp: datetime | None = None

    def evaluate(self, frame: pd.DataFrame, timestamp: datetime) -> RegimeIntelligenceReport:
        raw = classify_closed_ohlcv(frame)
        tracked = self.tracker.update(raw, timestamp)
        if self._last_input_timestamp is not None:
            gap = (timestamp.astimezone(self._last_input_timestamp.tzinfo) - self._last_input_timestamp).total_seconds()
            if gap > self.max_gap_seconds:
                self._history.clear()
        if tracked.accepted and (tracked.changed or tracked.reason == "current regime reaffirmed"):
            self._history.append(RegimeObservation(self.tracker.current_regime, raw.confidence, timestamp))
        self._history = self._history[-self.stability_window:]
        if not tracked.duplicate_timestamp and not tracked.stale_timestamp:
            self._last_input_timestamp = timestamp
        stability = evaluate_regime_stability(self._history, minimum_observations=min(5, self.stability_window))
        warnings = []
        if raw.regime == "TRANSITION":
            warnings.append("raw classifier indicates transition/uncertainty")
        if tracked.duplicate_timestamp:
            warnings.append("duplicate timestamp ignored; state not advanced")
        if tracked.stale_timestamp:
            warnings.append("out-of-order timestamp ignored; state not advanced")
        if not tracked.accepted and raw.regime != self.tracker.current_regime:
            warnings.append("regime change is unconfirmed; current regime retained")
        if stability.status in {"UNSTABLE", "MIXED", "INSUFFICIENT_DATA"}:
            warnings.append(f"regime stability status: {stability.status}")
        gate=evaluate_regime_research_gate(raw_regime=raw.regime,raw_confidence=raw.confidence,
            stable_regime=self.tracker.current_regime,candidate_regime=tracked.candidate_regime,
            stability_status=stability.status,stability_score=stability.stability_score,
            closed_candles=len(frame))
        warnings.extend(gate.reasons)
        return RegimeIntelligenceReport(raw.regime, raw.confidence, self.tracker.current_regime,
                                      tracked.candidate_regime, tracked.candidate_count, tracked.changed,
                                      stability, tracked, gate, tuple(dict.fromkeys(warnings)))


def evaluate_regime_report_only(frame: pd.DataFrame) -> dict:
    """Stateless detector helper; intentionally cannot update tracker."""
    report = classify_closed_ohlcv(frame)
    return report.to_dict()
