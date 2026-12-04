"""Parameter-surface robustness analysis for paper research; never authorizes trading."""
from dataclasses import dataclass
from math import isfinite
from statistics import median, pstdev


@dataclass(frozen=True, slots=True)
class SurfacePoint:
    atr_multiple: float
    reward_risk: float
    net_return_pct: float
    trade_count: int
    max_drawdown_pct: float = 0.0


@dataclass(frozen=True, slots=True)
class RobustnessReport:
    status: str
    robust_score: float
    point_count: int
    eligible_point_count: int
    neighbor_coverage: float
    median_return_pct: float | None
    return_dispersion_pct: float | None
    best_point: SurfacePoint | None
    reasons: tuple[str, ...]


def evaluate_parameter_surface(points, *, minimum_trades=20, minimum_points=5,
                             neighborhood_radius=1.01, minimum_coverage=0.6,
                             maximum_dispersion_pct=2.0):
    """Score local parameter stability using a 2-D neighborhood, not peak return.



    A neighborhood is defined by adjacent grid values on each axis (ratio <= radius).
    Missing grid cells reduce coverage. Promotion remains blocked on insufficient evidence
    or weak coverage/dispersion; this is a diagnostic gate, not a profit forecast.
    """
    if isinstance(minimum_trades, bool) or not isinstance(minimum_trades, int) or minimum_trades < 1:
        raise ValueError('minimum_trades must be a positive integer')
    if isinstance(minimum_points, bool) or not isinstance(minimum_points, int) or minimum_points < 3:
        raise ValueError('minimum_points must be an integer >= 3')
    for name, value in [('neighborhood_radius', neighborhood_radius), ('minimum_coverage', minimum_coverage), ('maximum_dispersion_pct', maximum_dispersion_pct)]:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
            raise ValueError(f'{name} must be finite')
    if neighborhood_radius <= 1 or not 0 < minimum_coverage <= 1 or maximum_dispersion_pct < 0:
        raise ValueError('invalid robustness thresholds')
    rows = list(points)
    if any(not isinstance(p, SurfacePoint) for p in rows):
        raise TypeError('points must contain SurfacePoint records')
    if len({(p.atr_multiple, p.reward_risk) for p in rows}) != len(rows):
        raise ValueError('duplicate parameter coordinates')
    for p in rows:
        vals=(p.atr_multiple,p.reward_risk,p.net_return_pct,p.max_drawdown_pct)
        if any(isinstance(v,bool) or not isinstance(v,(int,float)) or not isfinite(float(v)) for v in vals):
            raise ValueError('surface values must be finite numeric values')
        if p.atr_multiple <= 0 or p.reward_risk <= 0 or p.max_drawdown_pct < 0:
            raise ValueError('parameter values must be positive and drawdown non-negative')
        if isinstance(p.trade_count,bool) or not isinstance(p.trade_count,int) or p.trade_count < 0:
            raise ValueError('trade_count must be a non-negative integer')
    eligible=[p for p in rows if p.trade_count >= minimum_trades]
    if len(eligible) < minimum_points:
        return RobustnessReport('INSUFFICIENT_EVIDENCE',0.0,len(rows),len(eligible),0.0,None,None,None,('Not enough independently sampled parameter points with adequate trades.',))
    # Adjacent grid coordinates are identified by sorted unique axis levels.
    atr_levels=sorted({p.atr_multiple for p in rows}); rr_levels=sorted({p.reward_risk for p in rows})
    ai={v:i for i,v in enumerate(atr_levels)}; ri={v:i for i,v in enumerate(rr_levels)}
    all_coords={(ai[p.atr_multiple],ri[p.reward_risk]):p for p in rows}
    coords={(ai[p.atr_multiple],ri[p.reward_risk]):p for p in eligible}
    scored=[]
    for p in eligible:
        c=(ai[p.atr_multiple],ri[p.reward_risk])
        neighbors=[q for (x,y),q in coords.items() if max(abs(x-c[0]),abs(y-c[1]))<=1 and (x,y)!=c]
        if neighbors:
            returns=[q.net_return_pct for q in neighbors]+[p.net_return_pct]
            local_med=median(returns)
            dispersion=pstdev(returns) if len(returns)>1 else 0.0
            # Stability reward and evidence; penalize drawdown. Peak return is only a small tie-breaker.
            stability=max(0.0,1.0-dispersion/max(maximum_dispersion_pct,1e-9))
            positive_share=sum(r>0 for r in returns)/len(returns)
            score=max(0.0,min(100.0, 55*stability+30*positive_share+10*max(0.0,min(1.0,local_med/maximum_dispersion_pct if maximum_dispersion_pct else 0.0))+5*max(0.0,min(1.0,p.net_return_pct/10))))
            
            edge = p.atr_multiple in (min(atr_levels),max(atr_levels)) or p.reward_risk in (min(rr_levels),max(rr_levels))
            if edge: score *= 0.65
            scored.append((score,p,neighbors,dispersion))
    if not scored:
        return RobustnessReport('INSUFFICIENT_EVIDENCE',0.0,len(rows),len(eligible),0.0,None,None,None,('No eligible point has a populated local neighborhood.',))
    best=max(scored,key=lambda s:s[0])
    _,candidate,neighbors,disp=best
    c=(ai[candidate.atr_multiple],ri[candidate.reward_risk])
    expected=sum(1 for (x,y) in all_coords if (x,y)!=c and max(abs(x-c[0]),abs(y-c[1]))<=1)
    coverage=len(neighbors)/max(1,expected)
    coverage=min(1.0,coverage)
    returns=[q.net_return_pct for q in neighbors]
    overall_disp=pstdev([p.net_return_pct for p in eligible]) if len(eligible)>1 else 0.0
    score=best[0]*coverage
    reasons=[]
    if coverage<minimum_coverage: reasons.append('Local neighborhood coverage is below threshold.')
    if disp>maximum_dispersion_pct: reasons.append('Adjacent parameter performance is unstable.')
    if candidate.atr_multiple in (min(atr_levels),max(atr_levels)) or candidate.reward_risk in (min(rr_levels),max(rr_levels)):
        reasons.append('Selected point is on a grid boundary; expand the grid before promotion.')
    status='ROBUST_CANDIDATE' if score>=65 and coverage>=minimum_coverage and disp<=maximum_dispersion_pct and not reasons else 'FRAGILE'
    if status!='ROBUST_CANDIDATE' and not reasons: reasons.append('Robustness score did not meet promotion threshold.')
    return RobustnessReport(status,round(score,4),len(rows),len(eligible),round(coverage,4),median(returns),round(overall_disp,4),candidate,tuple(reasons))
