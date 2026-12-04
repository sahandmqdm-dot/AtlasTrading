"""Conservative research-only allocation of eligible strategy fleet candidates."""
from __future__ import annotations
from math import isfinite

def allocate_research_weights(fleet_report, *, risk_budget_pct=1.0, max_weight_pct=35.0, min_score=0.0):
    if not isinstance(fleet_report,dict) or not isinstance(fleet_report.get('candidates'),list):
        raise ValueError('fleet_report candidates list required')
    for value,name in ((risk_budget_pct,'risk_budget_pct'),(max_weight_pct,'max_weight_pct'),(min_score,'min_score')):
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not isfinite(float(value)): raise ValueError(f'{name} must be finite numeric')
    if not 0<risk_budget_pct<=100: raise ValueError('risk_budget_pct must be in (0,100]')
    if not 0<max_weight_pct<=100: raise ValueError('max_weight_pct must be in (0,100]')
    ranked=[]; rejected=[]
    for item in fleet_report['candidates']:
        key=f"{item.get('strategy_id')}@{item.get('version')}"
        if item.get('status')!='RANKED': rejected.append({'strategy':key,'reason':'Fleet candidate is not ranked'}); continue
        score=item.get('score'); exp=item.get('expectancy_net_r_mean'); dd=item.get('drawdown_r_mean')
        if any(isinstance(v,bool) or not isinstance(v,(int,float)) or not isfinite(float(v)) for v in (score,exp,dd)):
            rejected.append({'strategy':key,'reason':'Invalid ranking metrics'}); continue
        if score<=min_score or exp<=0 or dd<0:
            rejected.append({'strategy':key,'reason':'Score or expectancy below allocator threshold'}); continue
        # Conservative raw strength: score positive, tempered by average drawdown.
        strength=max(0.0,float(score))/(1.0+float(dd))
        if strength>0: ranked.append({'strategy':key,'strength':strength,'score':float(score),'expectancy':float(exp),'drawdown_r':float(dd)})
    weights={}
    remaining=float(risk_budget_pct); active=ranked[:]
    # Iterative capped proportional allocation; any unallocated budget stays cash.
    while active and remaining>1e-12:
        total=sum(x['strength'] for x in active)
        if total<=0: break
        capped=[]; next_active=[]
        for item in active:
            proposal=remaining*item['strength']/total
            room=max(0.0,float(max_weight_pct)-weights.get(item['strategy'],0.0))
            if proposal>=room-1e-12:
                capped.append((item,room))
            else: next_active.append(item)
        if not capped:
            for item in active:
                weights[item['strategy']]=weights.get(item['strategy'],0.0)+remaining*item['strength']/total
            remaining=0.0; break
        for item,room in capped:
            weights[item['strategy']]=weights.get(item['strategy'],0.0)+room
            remaining-=room
        active=next_active
    allocations=[]
    metrics={x['strategy']:x for x in ranked}
    for key,w in sorted(weights.items(),key=lambda kv:(-kv[1],kv[0])):
        m=metrics[key]
        allocations.append({'strategy':key,'weight_pct':round(w,6),'score':round(m['score'],4),'expectancy_net_r':round(m['expectancy'],5),'drawdown_r':round(m['drawdown_r'],4)})
    total=sum(weights.values())
    return {'status':'RESEARCH_ONLY','allocations':allocations,'rejected':rejected,
        'risk_budget_pct':float(risk_budget_pct),'allocated_pct':round(total,6),'unallocated_pct':round(max(0,float(risk_budget_pct)-total),6),
        'max_strategy_weight_pct':float(max_weight_pct),'concentration_cap_enforced':True,
        'correlation_adjusted':False,'warning':'Weights are research suggestions only. Correlation, portfolio drawdown, margin, liquidity, and execution costs are not jointly optimized.',
        'execution_enabled':False,'advisory_only':True}
