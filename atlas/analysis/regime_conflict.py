"""Cross-timeframe regime conflict scoring; heuristic research diagnostics only."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True, slots=True)
class RegimeTimeframeEvidence:
    regime: str
    confidence: float
    trend_direction: str = "NONE"
    transition: bool = False


@dataclass(frozen=True, slots=True)
class RegimeConflictReport:
    conflict_score: int
    status: str
    directional_conflict: bool
    regime_disagreement: bool
    transition_timeframes: tuple[str, ...]
    dominant_regime: str
    direction_bias: str
    per_timeframe: tuple[tuple[str, str, float, str], ...]
    warnings: tuple[str, ...]
    advisory_only: bool = True


_WEIGHTS={"5m":1,"15m":2,"1h":3,"4h":4,"1d":5}
_VALID={"TREND","RANGE","HIGH_VOLATILITY","BREAKOUT","TRANSITION"}


def evaluate_regime_conflict(evidence: Mapping[str,RegimeTimeframeEvidence]) -> RegimeConflictReport:
    if not isinstance(evidence,Mapping) or not evidence:
        raise ValueError("timeframe evidence mapping required")
    if any(tf not in _WEIGHTS for tf in evidence):
        raise ValueError("unsupported timeframe")
    for item in evidence.values():
        if not isinstance(item,RegimeTimeframeEvidence) or item.regime not in _VALID:
            raise ValueError("invalid regime evidence")
        if isinstance(item.confidence,bool) or not isinstance(item.confidence,(int,float)) or not 0<=item.confidence<=1:
            raise ValueError("confidence must be in [0,1]")
        if item.trend_direction not in {"UP","DOWN","NONE"}:
            raise ValueError("invalid trend direction")
    dirs={tf:item.trend_direction for tf,item in evidence.items() if item.trend_direction in {"UP","DOWN"} and item.confidence>=0.5}
    directional_conflict="UP" in dirs.values() and "DOWN" in dirs.values()
    regimes={tf:item.regime for tf,item in evidence.items() if item.regime!="TRANSITION" and item.confidence>=0.5}
    regime_disagreement=len(set(regimes.values()))>1
    transition_tfs=tuple(sorted(tf for tf,item in evidence.items() if item.regime=="TRANSITION" or item.transition))
    weighted_total=sum(_WEIGHTS[tf] for tf in evidence)
    penalty=0.0
    if directional_conflict:
        up=sum(_WEIGHTS[tf] for tf,d in dirs.items() if d=="UP")
        down=sum(_WEIGHTS[tf] for tf,d in dirs.items() if d=="DOWN")
        penalty+=35+15*min(up,down)/max(up,down)
    if regime_disagreement:
        penalty+=25
    penalty+=min(30.0, sum(_WEIGHTS[tf] for tf in transition_tfs)/max(weighted_total,1)*30)
    score=int(round(min(100.0,penalty)))
    status="CLEAR" if score<25 else "CAUTION" if score<50 else "HIGH_CONFLICT"
    regime_weights={}
    for tf,regime in regimes.items():
        regime_weights[regime]=regime_weights.get(regime,0)+_WEIGHTS[tf]
    dominant=max(regime_weights,key=regime_weights.get) if regime_weights else "UNKNOWN"
    direction_weights={}
    for tf,direction in dirs.items():
        direction_weights[direction]=direction_weights.get(direction,0)+_WEIGHTS[tf]
    direction_bias=max(direction_weights,key=direction_weights.get) if direction_weights else "NO_DIRECTION"
    warnings=[]
    if directional_conflict:warnings.append("directional disagreement across confident timeframes")
    if regime_disagreement:warnings.append("regime labels disagree across confident timeframes")
    if transition_tfs:warnings.append("transition/uncertain regime present on one or more timeframes")
    if len(evidence)<3:warnings.append("limited timeframe coverage; score may understate conflict")
    return RegimeConflictReport(score,status,directional_conflict,regime_disagreement,transition_tfs,dominant,direction_bias,
        tuple((tf,item.regime,float(item.confidence),item.trend_direction) for tf,item in sorted(evidence.items())),tuple(warnings))
