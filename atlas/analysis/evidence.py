"""Regime-aware evidence aggregation with source-independence discounting."""
from __future__ import annotations
from dataclasses import dataclass
from math import isfinite

@dataclass(frozen=True, slots=True)
class Evidence:
    name: str
    direction: int  # -1 bearish, 0 neutral, +1 bullish
    strength: float  # 0..1
    quality: float  # 0..1
    source_group: str  # shared source group prevents double counting
    regime: str = "any"

@dataclass(frozen=True, slots=True)
class EvidenceSummary:
    direction: str
    score: float
    confidence: float
    conflict: float
    effective_evidence_count: float
    accepted: bool
    reasons: tuple[str,...]

def aggregate_evidence(items: list[Evidence], *, current_regime: str,
                       min_confidence: float = 0.60, max_conflict: float = 0.45) -> EvidenceSummary:
    reasons=[]
    eligible=[]
    for e in items:
        if e.direction not in (-1,0,1): reasons.append(f"{e.name}: invalid direction"); continue
        if not all(isfinite(x) and 0<=x<=1 for x in (e.strength,e.quality)): reasons.append(f"{e.name}: invalid strength/quality"); continue
        if e.regime not in ("any",current_regime): continue
        if e.direction and e.strength and e.quality: eligible.append(e)
    # Only the strongest signal within each source group contributes, preventing duplicated indicators/data feeds.
    groups={}
    for e in eligible:
        w=e.strength*e.quality
        if e.source_group not in groups or w>groups[e.source_group][1]: groups[e.source_group]=(e,w)
    if not groups:
        return EvidenceSummary("HOLD",0,0,0,0,False,tuple(reasons+["no qualified independent evidence"]))
    bull=sum(w for e,w in groups.values() if e.direction>0)
    bear=sum(w for e,w in groups.values() if e.direction<0)
    total=bull+bear
    score=(bull-bear)/total if total else 0
    conflict=min(bull,bear)/total if total else 0
    direction="LONG" if score>0 else ("SHORT" if score<0 else "HOLD")
    # Conservative confidence: strength of directional margin, discounted for conflict and small evidence count.
    count=len(groups)
    confidence=min(1.0,abs(score)*(1-conflict)*min(1.0,count/3))
    accepted=direction!="HOLD" and confidence>=min_confidence and conflict<=max_conflict
    if conflict>max_conflict: reasons.append("cross-source directional conflict exceeds threshold")
    if confidence<min_confidence: reasons.append("confidence below acceptance threshold")
    if not accepted: direction="HOLD"
    return EvidenceSummary(direction,score,confidence,conflict,float(count),accepted,tuple(reasons))
