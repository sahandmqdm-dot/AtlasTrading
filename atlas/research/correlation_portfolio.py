"""Correlation-aware portfolio diagnostics. Research-only; never routes orders."""
from __future__ import annotations
from datetime import datetime, timezone
from math import isfinite, sqrt
from statistics import stdev


def _timestamp(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('timestamp must be non-empty string')
    s=value.strip().replace('Z','+00:00')
    try: dt=datetime.fromisoformat(s)
    except ValueError as exc: raise ValueError('timestamp must be ISO-8601') from exc
    if dt.tzinfo is None: raise ValueError('timestamp must include timezone')
    return dt.astimezone(timezone.utc).isoformat()


def _drawdown(returns):
    equity=peak=1.0; max_dd=0.0
    for r in returns:
        equity*=1.0+r
        peak=max(peak,equity)
        if peak>0: max_dd=max(max_dd,(peak-equity)/peak)
    return max_dd


def analyze_strategy_returns(strategy_returns, *, min_correlation_observations=20, correlation_threshold=0.8, stress_quantile=0.05):
    """Input: {strategy_name: [(timezone-aware ISO timestamp, net return), ...]}.
    Uses strict timestamp intersection (no zero-fill). Returns descriptive metrics only.
    """
    if not isinstance(strategy_returns,dict) or len(strategy_returns)<2: raise ValueError('at least two strategies required')
    if isinstance(min_correlation_observations,bool) or not isinstance(min_correlation_observations,int) or min_correlation_observations<2: raise ValueError('min correlation observations must be >=2')
    for name,value in [('correlation_threshold',correlation_threshold),('stress_quantile',stress_quantile)]:
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not isfinite(float(value)): raise ValueError(f'{name} must be finite')
    if not 0<correlation_threshold<=1 or not 0<stress_quantile<1: raise ValueError('thresholds out of range')
    parsed={}
    for name,rows in strategy_returns.items():
        if not isinstance(name,str) or not name.strip() or not isinstance(rows,(list,tuple)): raise ValueError('strategy names and observations must be valid')
        series={}
        for row in rows:
            if not isinstance(row,(list,tuple)) or len(row)!=2: raise ValueError('each observation must be (timestamp, return)')
            ts=_timestamp(row[0]); val=row[1]
            if isinstance(val,bool) or not isinstance(val,(int,float)) or not isfinite(float(val)): raise ValueError('returns must be finite numeric')
            if ts in series: raise ValueError(f'duplicate timestamp for {name}: {ts}')
            if float(val)<=-1: raise ValueError('returns must be greater than -100%')
            series[ts]=float(val)
        parsed[name]=series
    common=set.intersection(*(set(s) for s in parsed.values()))
    dates=sorted(common)
    if len(dates)<2: raise ValueError('insufficient common timestamps')
    aligned={k:[v[t] for t in dates] for k,v in parsed.items()}
    corr={}; pairs=[]; clusters=[]; warnings=[]
    for a in parsed:
        corr[a]={}
        for b in parsed:
            x,y=aligned[a],aligned[b]
            if len(x)<min_correlation_observations: corr[a][b]=None; continue
            if a==b: value=1.0
            else:
                sx,sy=stdev(x),stdev(y)
                if sx==0 or sy==0: value=None
                else:
                    mx=sum(x)/len(x); my=sum(y)/len(y)
                    value=sum((u-mx)*(v-my) for u,v in zip(x,y))/((len(x)-1)*sx*sy)
                    value=max(-1.0,min(1.0,value))
            corr[a][b]=round(value,6) if value is not None else None
            if a<b and value is not None and value>=correlation_threshold:
                pairs.append({'strategy_a':a,'strategy_b':b,'correlation':round(value,6)})
    if not pairs: warnings.append('No high-correlation pairs detected; this is not proof of diversification, especially with limited samples.')
    if len(dates)<min_correlation_observations: warnings.append('Common sample is below correlation minimum; correlations unavailable or incomplete.')
    n=len(parsed); equal={k:1/n for k in parsed}
    vol={k:stdev(v) if len(v)>1 else 0 for k,v in aligned.items()}
    inv={k:(1/vol[k] if vol[k]>0 else 0) for k in parsed}; total=sum(inv.values())
    inverse_vol={k:(inv[k]/total if total>0 else 1/n) for k in parsed}
    portfolios={}
    for label,weights in [('equal_weight',equal),('inverse_volatility',inverse_vol)]:
        ret=[sum(aligned[k][i]*weights[k] for k in parsed) for i in range(len(dates))]
        ordered=sorted(ret); index=max(0,min(len(ordered)-1,int(stress_quantile*len(ordered))))
        portfolios[label]={'weights_pct':{k:round(w*100,4) for k,w in weights.items()},
            'mean_return':sum(ret)/len(ret),'max_drawdown_pct':round(_drawdown(ret)*100,6),
            'worst_period_return':min(ret),'stress_quantile_return':ordered[index],
            'simultaneous_loss_periods':sum(r<0 for r in ret),'observations':len(ret)}
    return {'status':'RESEARCH_ONLY','common_observations':len(dates),'common_window_start':dates[0],'common_window_end':dates[-1],
        'timestamp_alignment':'strict intersection; missing observations are not zero-filled','correlation_matrix':corr,
        'high_correlation_pairs':pairs,'correlation_threshold':float(correlation_threshold),
        'portfolio_comparison':portfolios,'warnings':warnings,'execution_enabled':False,'advisory_only':True}


def allocate_correlation_penalized_research_weights(fleet_report, correlation_report, *, risk_budget_pct=1.0, max_weight_pct=35.0, min_score=0.0):
    """Allocate research budget with a simple neighbor-count correlation penalty.
    Strategy keys must match fleet candidates as strategy_id@version. Does not optimize covariance.
    """
    from math import isfinite
    if not isinstance(fleet_report,dict) or not isinstance(fleet_report.get('candidates'),list): raise ValueError('fleet candidates required')
    if not isinstance(correlation_report,dict) or not isinstance(correlation_report.get('high_correlation_pairs'),list): raise ValueError('correlation pairs required')
    for value,name in ((risk_budget_pct,'risk_budget_pct'),(max_weight_pct,'max_weight_pct'),(min_score,'min_score')):
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not isfinite(float(value)): raise ValueError(f'{name} must be finite numeric')
    if not 0<risk_budget_pct<=100 or not 0<max_weight_pct<=100: raise ValueError('allocation bounds invalid')
    pair_rows=correlation_report['high_correlation_pairs']; degree={}; seen=set()
    for row in pair_rows:
        if not isinstance(row,dict): continue
        a,b=row.get('strategy_a'),row.get('strategy_b'); corr=row.get('correlation')
        if not isinstance(a,str) or not isinstance(b,str) or a==b: continue
        if isinstance(corr,bool) or not isinstance(corr,(int,float)) or not isfinite(float(corr)): continue
        key=tuple(sorted((a,b)))
        if key in seen: continue
        seen.add(key); degree[a]=degree.get(a,0)+1; degree[b]=degree.get(b,0)+1
    eligible=[]; rejected=[]
    for c in fleet_report['candidates']:
        key=f"{c.get('strategy_id')}@{c.get('version')}"
        if c.get('status')!='RANKED': rejected.append({'strategy':key,'reason':'Not ranked'}); continue
        score,exp,dd=c.get('score'),c.get('expectancy_net_r_mean'),c.get('drawdown_r_mean')
        if any(isinstance(v,bool) or not isinstance(v,(int,float)) or not isfinite(float(v)) for v in (score,exp,dd)) or score<=min_score or exp<=0 or dd<0:
            rejected.append({'strategy':key,'reason':'Invalid metrics or below allocation floor'}); continue
        raw=float(score)/(1+float(dd)); penalized=raw/(1+degree.get(key,0))
        if penalized>0: eligible.append({'key':key,'strength':penalized,'correlation_neighbors':degree.get(key,0),'raw_strength':raw})
    weights={}; remaining=float(risk_budget_pct); active=list(eligible)
    while active and remaining>1e-10:
        denom=sum(x['strength'] for x in active)
        if denom<=0: break
        saturated=[]; unsaturated=[]
        for item in active:
            proposal=remaining*item['strength']/denom; room=max(0.0,float(max_weight_pct)-weights.get(item['key'],0))
            if proposal>=room-1e-12: saturated.append((item,room))
            else: unsaturated.append(item)
        if not saturated:
            for item in active: weights[item['key']]=weights.get(item['key'],0)+remaining*item['strength']/denom
            remaining=0; break
        for item,room in saturated: weights[item['key']]=weights.get(item['key'],0)+room; remaining-=room
        active=unsaturated
    allocation=[{'strategy':k,'weight_pct':round(v,6),'correlation_neighbors':degree.get(k,0)} for k,v in sorted(weights.items(),key=lambda x:(-x[1],x[0]))]
    return {'status':'RESEARCH_ONLY','allocations':allocation,'rejected':rejected,'allocated_pct':round(sum(weights.values()),6),
        'unallocated_pct':round(max(0,float(risk_budget_pct)-sum(weights.values())),6),'correlation_penalty':'strength divided by (1 + high-correlation neighbor count)',
        'covariance_optimized':False,'warning':'Neighbor-count penalty is a heuristic; pairwise correlation is not a full covariance or tail-risk optimizer. Weights are not trading instructions.',
        'execution_enabled':False,'advisory_only':True}


def analyze_regime_conditioned_risk(strategy_returns, regimes, *, weights=None, rolling_window=30, min_regime_observations=10, tail_pct=5.0):
    """Regime/rolling correlation, portfolio VaR/CVaR in return space; research-only.
    `regimes` maps UTC-normalized timestamps to labels; `weights` maps strategy keys to nonnegative weights.
    Missing dates use strict intersection; no zero fill.
    """
    from math import isfinite
    if not isinstance(strategy_returns,dict) or len(strategy_returns)<2: raise ValueError('at least two strategies required')
    if not isinstance(regimes,dict): raise ValueError('regimes must map timestamps to labels')
    if isinstance(rolling_window,bool) or not isinstance(rolling_window,int) or rolling_window<3: raise ValueError('rolling_window must be >=3')
    if isinstance(min_regime_observations,bool) or not isinstance(min_regime_observations,int) or min_regime_observations<2: raise ValueError('minimum regime sample must be >=2')
    if isinstance(tail_pct,bool) or not isinstance(tail_pct,(int,float)) or not isfinite(float(tail_pct)) or not 0<tail_pct<=50: raise ValueError('tail_pct must be in (0,50]')
    parsed={}
    for key,rows in strategy_returns.items():
        if not isinstance(key,str) or not key or not isinstance(rows,(list,tuple)): raise ValueError('invalid strategy series')
        series={}
        for row in rows:
            if not isinstance(row,(list,tuple)) or len(row)!=2: raise ValueError('invalid return row')
            ts=_timestamp(row[0]); val=row[1]
            if isinstance(val,bool) or not isinstance(val,(int,float)) or not isfinite(float(val)) or float(val)<=-1: raise ValueError('invalid finite return')
            if ts in series: raise ValueError('duplicate timestamp')
            series[ts]=float(val)
        parsed[key]=series
    regime_map={}
    for ts,label in regimes.items():
        norm=_timestamp(ts)
        if not isinstance(label,str) or not label.strip(): raise ValueError('regime label required')
        if norm in regime_map: raise ValueError('duplicate normalized regime timestamp')
        regime_map[norm]=label.strip().upper()
    common=sorted(set.intersection(*(set(v) for v in parsed.values())) & set(regime_map))
    if len(common)<2: raise ValueError('insufficient common timestamp and regime data')
    aligned={k:[v[t] for t in common] for k,v in parsed.items()}
    names=list(parsed)
    if weights is None: w={k:1/len(names) for k in names}
    else:
        if not isinstance(weights,dict) or set(weights)!=set(names): raise ValueError('weights must cover all strategies exactly')
        w={}
        for k,v in weights.items():
            if isinstance(v,bool) or not isinstance(v,(int,float)) or not isfinite(float(v)) or v<0: raise ValueError('weights must be finite and nonnegative')
            w[k]=float(v)
        total=sum(w.values())
        if total<=0: raise ValueError('weights sum must be positive')
        w={k:v/total for k,v in w.items()}
    portfolio=[sum(aligned[k][i]*w[k] for k in names) for i in range(len(common))]
    def tail_stats(values):
        if not values: return {'var_loss_pct':None,'cvar_loss_pct':None,'tail_count':0}
        sorted_vals=sorted(values); count=max(1,int(len(values)*float(tail_pct)/100))
        tail=sorted_vals[:count]
        # loss convention: positive values represent loss; negative means gain
        return {'var_loss_pct':round(-tail[-1]*100,6),'cvar_loss_pct':round(-sum(tail)/len(tail)*100,6),'tail_count':len(tail)}
    regime_metrics={}; regime_correlations={}
    for label in sorted(set(regime_map[t] for t in common)):
        regime_idx=[i for i,t in enumerate(common) if regime_map[t]==label]
        if len(regime_idx)<min_regime_observations:
            regime_correlations[label]={'status':'INSUFFICIENT_SAMPLE','observations':len(regime_idx),'matrix':None}
        else:
            matrix={}
            for a in names:
                matrix[a]={}
                for b in names:
                    x=[aligned[a][i] for i in regime_idx]; y=[aligned[b][i] for i in regime_idx]
                    if a==b: value=1.0
                    else:
                        sx,sy=stdev(x),stdev(y)
                        if sx==0 or sy==0: value=None
                        else:
                            mx=sum(x)/len(x); my=sum(y)/len(y)
                            value=sum((u-mx)*(v-my) for u,v in zip(x,y))/((len(x)-1)*sx*sy)
                    matrix[a][b]=round(max(-1,min(1,value)),6) if value is not None else None
            regime_correlations[label]={'status':'DESCRIPTIVE','observations':len(regime_idx),'matrix':matrix}
    for label in sorted(set(regime_map[t] for t in common)):
        idx=[i for i,t in enumerate(common) if regime_map[t]==label]; vals=[portfolio[i] for i in idx]
        if len(vals)<min_regime_observations:
            regime_metrics[label]={'observations':len(vals),'status':'INSUFFICIENT_SAMPLE','metrics':None}; continue
        regime_metrics[label]={'observations':len(vals),'status':'DESCRIPTIVE','mean_return':sum(vals)/len(vals),'max_drawdown_pct':round(_drawdown(vals)*100,6),**tail_stats(vals)}
    rolling={}
    for i in range(rolling_window-1,len(common)):
        window_idx=range(i-rolling_window+1,i+1); timestamp=common[i]; pair_values={}
        for a in names:
            for b in names:
                x=[aligned[a][j] for j in window_idx]; y=[aligned[b][j] for j in window_idx]
                if a==b: value=1.0
                else:
                    sx,sy=stdev(x),stdev(y)
                    if sx==0 or sy==0: value=None
                    else:
                        mx=sum(x)/len(x); my=sum(y)/len(y)
                        value=sum((u-mx)*(v-my) for u,v in zip(x,y))/((len(x)-1)*sx*sy)
                pair_values.setdefault(a,{})[b]=round(max(-1,min(1,value)),6) if value is not None else None
        rolling[timestamp]=pair_values
    alerts=[]; previous=None
    for ts,mat in rolling.items():
        for a in names:
            for b in names:
                if a>=b: continue
                current=mat[a][b]
                old=previous[a][b] if previous is not None else None
                if current is not None and current>=0.8:
                    alerts.append({'timestamp':ts,'type':'HIGH_ROLLING_CORRELATION','pair':[a,b],'value':current,'severity':'WARNING'})
                if current is not None and old is not None and abs(current-old)>=0.3:
                    alerts.append({'timestamp':ts,'type':'CORRELATION_SHIFT','pair':[a,b],'previous':old,'current':current,'delta':round(current-old,6),'severity':'WARNING'})
        previous=mat
    overall=tail_stats(portfolio)
    return {'status':'RESEARCH_ONLY','observations':len(common),'window_start':common[0],'window_end':common[-1],
        'normalized_weights_pct':{k:round(v*100,6) for k,v in w.items()},'portfolio_tail_risk':overall,
        'regime_metrics':regime_metrics,'regime_correlations':regime_correlations,'rolling_correlations':rolling,'rolling_window':rolling_window,
        'regime_sample_floor':min_regime_observations,'tail_pct':float(tail_pct),'rolling_correlation_alerts':alerts,
        'warnings':['VaR/CVaR are historical empirical estimates, not predictive guarantees.','Regime labels are provided externally; classification quality is not validated here.','No execution, margin, liquidity, slippage, or market-impact modeling in this module.'],
        'execution_enabled':False,'advisory_only':True}
