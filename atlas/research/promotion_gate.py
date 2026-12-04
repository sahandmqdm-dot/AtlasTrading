"""Fail-closed strategy/agent promotion gate. Paper research only."""
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True, slots=True)
class PromotionReport:
    status: str
    score: float
    reasons: tuple[str, ...]
    evidence_status: str
    robustness_status: str
    regime_status: str
    walk_forward_windows: int
    positive_walk_forward_pct: float | None
    paper_only: bool = True
    live_execution_authorized: bool = False


def evaluate_promotion_gate(*, evidence_report, robustness_report, regime_report,
                           walk_forward_returns, minimum_windows=5,
                           minimum_positive_windows_pct=60.0,
                           require_positive_regime_expectancy=True):
    """Aggregate evidence layers. Any missing, weak, or contradictory proof blocks promotion."""
    if isinstance(minimum_windows,bool) or not isinstance(minimum_windows,int) or minimum_windows<1:
        raise ValueError('minimum_windows must be a positive integer')
    if isinstance(minimum_positive_windows_pct,bool) or not isinstance(minimum_positive_windows_pct,(int,float)) or not isfinite(float(minimum_positive_windows_pct)) or not 0<=minimum_positive_windows_pct<=100:
        raise ValueError('minimum_positive_windows_pct must be finite and in [0,100]')
    returns=list(walk_forward_returns or [])
    for value in returns:
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not isfinite(float(value)):
            raise ValueError('walk_forward_returns must be finite numeric values')
    reasons=[]
    evidence_status=getattr(evidence_report,'status',None)
    robust_status=getattr(robustness_report,'status',None)
    regime_status=getattr(regime_report,'status',None)
    if evidence_status!='PAPER_RESEARCH_READY':
        reasons.append(f'Evidence gate blocked: {evidence_status or "missing report"}')
    if robust_status!='ROBUST_CANDIDATE':
        reasons.append(f'Parameter robustness blocked: {robust_status or "missing report"}')
    if regime_status!='RESEARCH_READY':
        reasons.append(f'Regime edge assessment blocked: {regime_status or "missing report"}')
    regimes=getattr(regime_report,'regimes',()) if regime_report is not None else ()
    if not regimes:
        reasons.append('Regime-level metrics are missing')
    for metric in regimes:
        if not getattr(metric,'sufficient_sample',False):
            reasons.append(f'{getattr(metric,"regime","UNKNOWN")}: sample is insufficient')
        if require_positive_regime_expectancy and getattr(metric,'expectancy',0)<=0:
            reasons.append(f'{getattr(metric,"regime","UNKNOWN")}: non-positive expectancy')
    n=len(returns)
    positive_pct=100*sum(v>0 for v in returns)/n if n else None
    if n<minimum_windows:
        reasons.append(f'Walk-forward windows insufficient: {n}/{minimum_windows}')
    if positive_pct is None or positive_pct<minimum_positive_windows_pct:
        reasons.append('Positive walk-forward window ratio below threshold or unavailable')
    robust_score=getattr(robustness_report,'robust_score',0.0) if robustness_report is not None else 0.0
    evidence_expectancy=getattr(evidence_report,'net_expectancy_r',None) if evidence_report is not None else None
    score=max(0.0,min(100.0,float(robust_score)))
    if evidence_expectancy is not None and evidence_expectancy>0 and positive_pct is not None:
        score=min(100.0,score*0.7+positive_pct*0.2+min(10.0,evidence_expectancy*10))
    status='PROMOTION_CANDIDATE' if not reasons else 'BLOCKED'
    if not reasons:
        reasons.append('All research promotion criteria passed. Paper-only; not execution authorization.')
    return PromotionReport(status,round(score,4),tuple(reasons),evidence_status or 'MISSING',
        robust_status or 'MISSING',regime_status or 'MISSING',n,
        round(positive_pct,3) if positive_pct is not None else None)
