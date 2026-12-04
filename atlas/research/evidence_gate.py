"""Fail-closed strategy evidence gate; research/paper only, never execution permission."""
from __future__ import annotations
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True, slots=True)
class EvidenceReport:
    status: str
    reasons: tuple[str, ...]
    trade_count: int
    net_expectancy_r: float | None
    profit_factor: float | None
    max_drawdown_r: float | None
    positive_windows_pct: float | None
    cost_model_present: bool
    advisory_only: bool = True


def evaluate_strategy_evidence(*, trade_returns_r, window_returns_r, costs_included: bool,
                              min_trades: int = 100, min_expectancy_r: float = 0.0,
                              min_profit_factor: float = 1.2, max_drawdown_r: float = 10.0,
                              min_positive_windows_pct: float = 60.0) -> EvidenceReport:
    """Returns PAPER_RESEARCH_READY only when all conservative descriptive gates pass.

    Returns must be chronological OOS net-R observations after costs. Ambiguous
    trades should be excluded by the caller and counted separately in its audit.
    This gate does not establish statistical significance or authorize live trades.
    """
    def clean(values, name):
        if values is None:
            raise ValueError(f'{name} must be a sequence')
        out=[]
        for value in values:
            if isinstance(value, bool):
                raise ValueError(f'{name} must contain finite numeric values')
            try: number=float(value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f'{name} must contain finite numeric values') from exc
            if not isfinite(number):
                raise ValueError(f'{name} must contain finite numeric values')
            out.append(number)
        return out
    trades=clean(trade_returns_r, 'trade_returns_r')
    windows=clean(window_returns_r, 'window_returns_r')
    for value, name in ((min_trades,'min_trades'),(min_expectancy_r,'min_expectancy_r'),
                        (min_profit_factor,'min_profit_factor'),(max_drawdown_r,'max_drawdown_r'),
                        (min_positive_windows_pct,'min_positive_windows_pct')):
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not isfinite(float(value)):
            raise ValueError(f'{name} must be finite numeric')
    if min_trades<1 or min_expectancy_r<0 or min_profit_factor<=0 or max_drawdown_r<0 or not 0<=min_positive_windows_pct<=100:
        raise ValueError('Invalid evidence gate thresholds')
    if not isinstance(costs_included,bool):
        raise ValueError('costs_included must be boolean')
    n=len(trades); expectancy=sum(trades)/n if n else None
    wins=sum(x for x in trades if x>0); losses=abs(sum(x for x in trades if x<0))
    pf=wins/losses if losses>0 else (float('inf') if wins>0 else None)
    equity=peak=dd=0.0
    for value in trades:
        equity+=value; peak=max(peak,equity); dd=max(dd,peak-equity)
    positive_pct=100*sum(x>0 for x in windows)/len(windows) if windows else None
    reasons=[]
    if n<min_trades: reasons.append(f'Insufficient OOS trades: {n}/{min_trades}')
    if not costs_included: reasons.append('Net-cost model not confirmed; gross-only evidence cannot pass')
    if expectancy is None or expectancy<=min_expectancy_r: reasons.append('Net expectancy does not exceed threshold')
    if pf is None or pf<min_profit_factor: reasons.append('Profit factor below threshold or unavailable')
    if dd>max_drawdown_r: reasons.append('Maximum drawdown exceeds threshold')
    if positive_pct is None or positive_pct<min_positive_windows_pct: reasons.append('Positive OOS windows below threshold or unavailable')
    if not windows: reasons.append('No OOS window evidence supplied')
    status='PAPER_RESEARCH_READY' if not reasons else ('INSUFFICIENT_EVIDENCE' if n<min_trades or not windows or not costs_included else 'REJECT')
    return EvidenceReport(status,tuple(reasons) or ('All configured descriptive gates passed; paper research only.',),n,
        round(expectancy,6) if expectancy is not None else None,
        round(pf,6) if pf is not None and isfinite(pf) else pf,
        round(dd,6) if n else None, round(positive_pct,3) if positive_pct is not None else None,
        costs_included, True)
