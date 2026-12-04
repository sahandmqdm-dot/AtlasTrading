"""Robust descriptive statistics and paired strategy comparison for research-only trade R.

No strategy selection, fitting, or trading decisions are made here. Inputs must be
returns in R units, preferably from chronologically aligned out-of-sample trades.
"""
from __future__ import annotations
from math import isfinite, sqrt
from statistics import fmean, median, stdev
import random


def _clean(values):
    out=[]
    for x in values:
        if isinstance(x,bool): raise ValueError('Trade returns must be numeric, not bool')
        try: v=float(x)
        except (TypeError,ValueError,OverflowError) as exc: raise ValueError('Trade returns must be finite numeric values') from exc
        if not isfinite(v): raise ValueError('Trade returns must be finite')
        out.append(v)
    return out


def _bootstrap_ci(values, *, runs=3000, block_size=3, seed=19):
    n=len(values)
    if n<2: return {'lower':None,'upper':None,'runs':0,'block_size':block_size}
    if isinstance(runs,bool) or not isinstance(runs,int) or runs<100: raise ValueError('runs must be integer >=100')
    if isinstance(block_size,bool) or not isinstance(block_size,int) or block_size<1: raise ValueError('block_size must be positive integer')
    rng=random.Random(seed); means=[]
    for _ in range(runs):
        sample=[]
        while len(sample)<n:
            start=rng.randrange(n)
            sample.extend(values[(start+k)%n] for k in range(block_size))
        means.append(fmean(sample[:n]))
    means.sort()
    return {'lower':round(means[int(.025*(runs-1))],6),'upper':round(means[int(.975*(runs-1))],6),'runs':runs,'block_size':block_size}


def summarize_returns(returns, *, bootstrap_runs=3000, block_size=3, seed=19):
    """Compute net-R distribution metrics; all metrics are trade-level, not daily Sharpe."""
    x=_clean(returns); n=len(x)
    if not n:
        return {'n':0,'mean_r':None,'median_r':None,'std_r':None,'win_rate_pct':None,'profit_factor':None,'max_drawdown_r':None,'downside_mean_r':None,'trade_sharpe_like':None,'mean_ci_block_bootstrap_95':_bootstrap_ci([],runs=bootstrap_runs,block_size=block_size,seed=seed),'reliability':'INSUFFICIENT_SAMPLE'}
    wins=[v for v in x if v>0]; losses=[v for v in x if v<0
]
    pf=sum(wins)/abs(sum(losses)) if losses and sum(losses)!=0 else (None if not wins else None)
    equity=peak=dd=0.0
    for v in x:
        equity+=v; peak=max(peak,equity); dd=min(dd,equity-peak)
    downside=[v for v in x if v<0]
    sd=stdev(x) if n>=2 else None
    return {'n':n,'mean_r':round(fmean(x),6),'median_r':round(median(x),6),'std_r':round(sd,6) if sd is not None else None,
      'win_rate_pct':round(100*len(wins)/n,3),'profit_factor':round(pf,6) if pf is not None else None,
      'max_drawdown_r':round(dd,6),'downside_mean_r':round(fmean(downside),6) if downside else 0.0,
      'trade_sharpe_like':round(fmean(x)/sd*sqrt(n),6) if sd and sd>0 else None,
      'mean_ci_block_bootstrap_95':_bootstrap_ci(x,runs=bootstrap_runs,block_size=block_size,seed=seed),
      'reliability':'LOW_SAMPLE' if n<30 else ('MODERATE_SAMPLE' if n<100 else 'DESCRIPTIVE_ONLY')}


def compare_strategies(strategy_returns, *, bootstrap_runs=3000, block_size=3, seed=19):
    """Summarize independent strategy return lists; paired comparison only when index-aligned.

    Mapping keys are strategy names. If lists are same-length, the report includes a
    paired mean difference CI, but alignment is caller responsibility and must mean
    same OOS dates/trade opportunities, not merely same list length.
    """
    if not isinstance(strategy_returns,dict) or not strategy_returns: raise ValueError('strategy_returns must be a non-empty mapping')
    summaries={name:summarize_returns(vals,bootstrap_runs=bootstrap_runs,block_size=block_size,seed=seed) for name,vals in strategy_returns.items()}
    names=list(strategy_returns); paired={}
    for i,a in enumerate(names):
        for b in names[i+1:]:
            x=_clean(strategy_returns[a]); y=_clean(strategy_returns[b])
            if len(x)!=len(y) or not x: paired[f'{a}__minus__{b}']={'paired':False,'reason':'Unequal or empty arrays; no paired inference'}; continue
            d=[u-v for u,v in zip(x,y)]
            paired[f'{a}__minus__{b}']={'paired':True,'n':len(d),'mean_difference_r':round(fmean(d),6),'ci_95_block_bootstrap':_bootstrap_ci(d,runs=bootstrap_runs,block_size=block_size,seed=seed+1)}
    return {'status':'RESEARCH_ONLY','strategies':summaries,'paired_differences':paired,'warning':'Paired intervals require chronological, opportunity-aligned arrays. Trade-level observations may be dependent; block bootstrap is approximate. This is descriptive, not a ranking approval.'}
