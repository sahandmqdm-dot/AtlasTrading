"""Leakage-conscious OOS validation with fold diagnostics and block bootstrap."""
from __future__ import annotations
from math import isfinite
from statistics import fmean
import random
from atlas.trading.backtest import walk_forward_backtest, _timeframe_seconds


def _bootstrap_mean_ci(values, *, runs=2000, seed=7, block_size=1):
    vals=list(map(float,values))
    if not vals:
        return {"lower":None,"upper":None,"samples":0,"bootstrap_runs":0,"block_size":block_size}
    if isinstance(runs,bool) or not isinstance(runs,int) or runs<100:
        raise ValueError("bootstrap_runs must be an integer >=100")
    if isinstance(block_size,bool) or not isinstance(block_size,int) or block_size<1:
        raise ValueError("block_size must be a positive integer")
    rng=random.Random(seed); means=[]
    n=len(vals)
    for _ in range(runs):
        sample=[]
        while len(sample)<n:
            start=rng.randrange(n)
            sample.extend(vals[(start+k)%n] for k in range(block_size))
        means.append(fmean(sample[:n]))
    means.sort()
    return {"lower":round(means[int(.025*(runs-1))],5),
            "upper":round(means[int(.975*(runs-1))],5),
            "samples":n,"bootstrap_runs":runs,"block_size":block_size}


def _regime_summary(trades):
    out={}
    for t in trades:
        key=t.get("regime") or "UNKNOWN"
        out.setdefault(key,[]).append(float(t["net_r"]))
    return {k:{"trades":len(v),"expectancy_net_r":round(fmean(v),5),
                "total_net_r":round(sum(v),4)} for k,v in out.items()}


def _dataset_diagnostics(rows):
    if len(rows)<2:
        return {"bar_interval_seconds":None,"missing_intervals":0,"gap_count":0,"max_gap_seconds":0,"duplicate_timestamps":0}
    seconds=_timeframe_seconds(rows[0].timeframe)
    deltas=[(b.timestamp-a.timestamp).total_seconds() for a,b in zip(rows,rows[1:])]
    missing=sum(max(0,round(d/seconds)-1) for d in deltas if d>seconds*1.01)
    gaps=[d for d in deltas if d>seconds*1.01]
    return {"bar_interval_seconds":seconds,"missing_intervals":missing,"gap_count":len(gaps),
            "max_gap_seconds":max(gaps,default=0),"duplicate_timestamps":len(rows)-len({x.timestamp for x in rows})}


def validate_oos(candles, *, train_bars=500,test_bars=200,step_bars=None,warmup=60,
                 horizon=32,fee_bps=5,slippage_bps=2,funding_bps_per_8h=1,
                 threshold=2.25,bootstrap_runs=2000,bootstrap_block_size=5):
    rows=list(candles)
    if any(c.timestamp.tzinfo is None or c.timestamp.utcoffset() is None for c in rows):
        raise ValueError("OOS candles must have timezone-aware timestamps")
    if len({c.timestamp for c in rows})!=len(rows):
        raise ValueError("Duplicate OOS candle timestamps")
    rows.sort(key=lambda c:c.timestamp)
    step=test_bars if step_bars is None else step_bars
    if isinstance(train_bars,bool) or not isinstance(train_bars,int) or train_bars< warmup:
        raise ValueError('train_bars must be integer >= warmup')
    if isinstance(test_bars,bool) or not isinstance(test_bars,int) or test_bars<20:
        raise ValueError('test_bars must be integer >=20')
    if isinstance(step,bool) or not isinstance(step,int) or step<test_bars:
        raise ValueError('step_bars must be integer >= test_bars to prevent overlapping OOS folds')
    if isinstance(warmup,bool) or not isinstance(warmup,int) or warmup<60:
        raise ValueError('warmup must be integer >=60')
    if isinstance(horizon,bool) or not isinstance(horizon,int) or horizon<1:
        raise ValueError('horizon must be positive integer')
    if isinstance(bootstrap_runs,bool) or not isinstance(bootstrap_runs,int) or bootstrap_runs<100:
        raise ValueError('bootstrap_runs must be integer >=100')
    if isinstance(bootstrap_block_size,bool) or not isinstance(bootstrap_block_size,int) or bootstrap_block_size<1:
        raise ValueError('bootstrap_block_size must be positive integer')
    if len({x.timestamp for x in rows})!=len(rows):
        raise ValueError('Duplicate candle timestamps')
    if len(rows)<train_bars+test_bars:
        raise ValueError('Insufficient data for one OOS fold')
    folds=[]; trades=[]; start=train_bars
    while start+test_bars<=len(rows):
        train=rows[start-train_bars:start]
        test=rows[start:start+test_bars]
        combined=train+test
        result=walk_forward_backtest(combined,warmup=len(train),horizon=horizon,
            fee_bps=fee_bps,slippage_bps=slippage_bps,
            funding_bps_per_8h=funding_bps_per_8h,threshold=threshold)
        # Backtest trade indices are local to combined. Only accept trades whose
        # entry and exit indices are wholly inside the OOS segment.
        oos_trades=[]
        for t in result['trades']:
            if t['entry_index']>=len(train) and t['exit_index']<len(combined):
                oos_trades.append({**t,'entry_index':t['entry_index']-len(train)+start,
                                  'exit_index':t['exit_index']-len(train)+start})
        trades.extend(oos_trades)
        net=[float(t['net_r']) for t in oos_trades]
        wins=[x for x in net if x>0]; losses=[x for x in net if x<0]
        pf=sum(wins)/abs(sum(losses)) if losses and sum(losses)!=0 else None
        eq=peak=dd=0.0
        for r in net:
            eq+=r; peak=max(peak,eq); dd=min(dd,eq-peak)
        folds.append({'train_start':train[0].timestamp.isoformat(),'train_end':train[-1].timestamp.isoformat(),
            'test_start':test[0].timestamp.isoformat(),'test_end':test[-1].timestamp.isoformat(),
            'trades':len(oos_trades),'ambiguous':result['ambiguous_count'],
            'expectancy_net_r':round(fmean(net),5) if net else None,
            'profit_factor_net':round(pf,4) if pf is not None else None,
            'max_drawdown_r':round(dd,4),'net_r':round(sum(net),4),
            'regime_summary':_regime_summary(oos_trades)})
        start+=step
    net=[float(t['net_r']) for t in trades]
    wins=[x for x in net if x>0]; losses=[x for x in net if x<0]
    total=sum(net); pf=sum(wins)/abs(sum(losses)) if losses and sum(losses)!=0 else None
    positive=sum(f['net_r']>0 for f in folds)
    return {'status':'RESEARCH_ONLY','fold_count':len(folds),'trade_count':len(trades),
        'ambiguous_count':sum(f['ambiguous'] for f in folds),
        'win_rate_pct':round(100*len(wins)/len(net),2) if net else None,
        'expectancy_net_r':round(fmean(net),5) if net else None,
        'profit_factor_net':round(pf,4) if pf is not None else None,
        'total_net_r':round(total,4),'positive_fold_pct':round(100*positive/len(folds),2) if folds else None,
        'expectancy_ci_95':_bootstrap_mean_ci(net,runs=bootstrap_runs,block_size=bootstrap_block_size),
        'expectancy_ci_iid_95':_bootstrap_mean_ci(net,runs=bootstrap_runs,block_size=1),
        'folds':folds,'trades':trades,'dataset_diagnostics':_dataset_diagnostics(rows),
        'assumptions':{'fixed_rules_no_training_fit':True,'non_overlapping_test_folds':step>=test_bars,
            'fee_bps_per_side':fee_bps,'slippage_bps_per_side':slippage_bps,
            'funding_estimate_bps_per_8h':funding_bps_per_8h,
            'funding_sign_convention':'positive_rate_debits_longs_credits_shorts',
            'ambiguous_same_candle_excluded':True,'block_bootstrap_preserves_local_trade_order':True,
            'bootstrap_block_size':bootstrap_block_size},
        'warning':'Research-only heuristic; estimated costs, bootstrap assumptions, and small samples may distort uncertainty. This does not establish an edge.'}
