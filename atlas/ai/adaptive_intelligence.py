"""Regime-aware agent evidence weighting and dependence-aware consensus (advisory only)."""
from dataclasses import dataclass
from math import isfinite
from statistics import mean

REGIMES=('TREND','RANGE','HIGH_VOLATILITY','UNKNOWN')

@dataclass(frozen=True,slots=True)
class AgentEvidence:
    agent:str
    regime:str
    samples:int
    accuracy:float
    brier:float
    confidence:float
    independence_group:str=''
    time_blocks:int=1

@dataclass(frozen=True,slots=True)
class AgentWeight:
    agent:str
    regime:str
    weight:float
    status:str
    samples:int
    reason:str

@dataclass(frozen=True,slots=True)
class AdaptiveConsensus:
    side:str
    weighted_agreement:float
    effective_agents:float
    confidence_mean:float|None
    conflict:str
    status:str
    agent_weights:tuple[AgentWeight,...]
    reasons:tuple[str,...]
    advisory_only:bool=True
    execution_authorized:bool=False


def build_regime_weights(evidence, *, minimum_samples=30, minimum_time_blocks=1, prior_weight=20.0):
    if isinstance(minimum_samples,bool) or not isinstance(minimum_samples,int) or minimum_samples<1:
        raise ValueError('minimum_samples must be positive integer')
    if isinstance(minimum_time_blocks,bool) or not isinstance(minimum_time_blocks,int) or minimum_time_blocks<1:
        raise ValueError('minimum_time_blocks must be positive integer')
    if isinstance(prior_weight,bool) or not isinstance(prior_weight,(int,float)) or not isfinite(float(prior_weight)) or prior_weight<=0:
        raise ValueError('prior_weight must be finite and positive')
    rows=list(evidence)
    if any(not isinstance(x,AgentEvidence) for x in rows): raise TypeError('evidence rows must be AgentEvidence')
    if len({(x.agent,x.regime) for x in rows})!=len(rows): raise ValueError('duplicate agent/regime evidence')
    for x in rows:
        if not x.agent.strip() or not x.regime.strip() or not x.independence_group.strip(): raise ValueError('agent, regime, and independence_group required')
        if isinstance(x.samples,bool) or not isinstance(x.samples,int) or x.samples<0: raise ValueError('samples invalid')
        for name,value in [('accuracy',x.accuracy),('brier',x.brier),('confidence',x.confidence)]:
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not isfinite(float(value)): raise ValueError(f'{name} must be finite')
        if not 0<=x.accuracy<=1 or x.brier<0 or not 0<=x.confidence<=1: raise ValueError('evidence metrics out of range')
    result=[]
    for x in rows:
        if x.samples<minimum_samples or x.time_blocks<minimum_time_blocks:
            reason = (f'Insufficient samples: {x.samples}/{minimum_samples}' if x.samples<minimum_samples
                      else f'Insufficient independent UTC-day blocks: {x.time_blocks}/{minimum_time_blocks}')
            result.append(AgentWeight(x.agent,x.regime,0.0,'UNRANKED',x.samples,reason));continue
        # Shrink empirical accuracy toward neutral 50% and penalize Brier; confidence is not trusted as performance.
        shrunk=(x.samples*x.accuracy+prior_weight*.5)/(x.samples+prior_weight)
        reliability=max(0.0,2*shrunk-1)
        calibration=max(0.0,1.0-min(1.0,x.brier))
        weight=reliability*calibration
        result.append(AgentWeight(x.agent,x.regime,round(weight,6),'ELIGIBLE' if weight>0 else 'NEUTRAL',x.samples,'Bayesian-style shrinkage and Brier penalty; confidence excluded from weight'))
    return tuple(result)


def evaluate_adaptive_consensus(votes, weights, *, minimum_effective_agents=2.0, minimum_agreement=0.60, max_group_share=0.70):
    """Weights directional votes by realized regime evidence and downweights shared groups."""
    for n,v in [('minimum_effective_agents',minimum_effective_agents),('minimum_agreement',minimum_agreement),('max_group_share',max_group_share)]:
        if isinstance(v,bool) or not isinstance(v,(int,float)) or not isfinite(float(v)): raise ValueError(f'{n} must be finite')
    if minimum_effective_agents<=0 or not 0<minimum_agreement<=1 or not 0<max_group_share<=1: raise ValueError('invalid consensus thresholds')
    ws=list(weights); vs=list(votes)
    weight_map={(w.agent,w.regime):w for w in ws}
    if len(weight_map)!=len(ws): raise ValueError('duplicate weights')
    groups={}
    prepared=[]
    for v in vs:
        if not isinstance(v,dict): raise ValueError('votes must be dictionaries')
        agent=v.get('agent'); regime=str(v.get('regime','UNKNOWN')).upper(); side=v.get('side'); confidence=v.get('confidence')
        if not isinstance(agent,str) or not agent.strip() or side not in ('LONG','SHORT','HOLD'): raise ValueError('invalid vote')
        if isinstance(confidence,bool) or not isinstance(confidence,(int,float)) or not isfinite(float(confidence)) or not 0<=confidence<=1: raise ValueError('confidence invalid')
        w=weight_map.get((agent,regime))
        if w is None or w.status!='ELIGIBLE' or side=='HOLD' or w.weight<=0: continue
        group=v.get('independence_group')
        if not isinstance(group,str) or not group.strip(): raise ValueError('independence_group required')
        prepared.append((agent,regime,side,float(confidence),w.weight,group))
        groups.setdefault(group,[]).append(w.weight)
    # Cap each shared evidence/source group to reduce correlated vote dominance.
    caps={g:min(sum(vals),max_group_share*sum(x[4] for x in prepared)) for g,vals in groups.items()}
    adjusted=[]
    for row in prepared:
        a,r,s,c,w,g=row; total=sum(groups[g]); scale=caps[g]/total if total else 0
        adjusted.append((a,r,s,c,w*scale,g))
    long_weight=sum(x[4] for x in adjusted if x[2]=='LONG'); short_weight=sum(x[4] for x in adjusted if x[2]=='SHORT')
    total=long_weight+short_weight
    side='NONE' if total<=0 else ('LONG' if long_weight>short_weight else 'SHORT' if short_weight>long_weight else 'MIXED')
    agree=max(long_weight,short_weight)/total if total else 0.0
    # Kish effective sample size: discounts concentration in weights.
    effective=(total*total/sum(x[4]*x[4] for x in adjusted)) if adjusted and sum(x[4]*x[4] for x in adjusted)>0 else 0.0
    mean_conf=mean(x[3] for x in adjusted) if adjusted else None
    conflict='HIGH' if side=='MIXED' or agree<0.5 else ('MEDIUM' if agree<minimum_agreement else 'LOW')
    reasons=[]
    if effective<minimum_effective_agents: reasons.append('Effective independent-agent count below threshold')
    if agree<minimum_agreement: reasons.append('Weighted directional agreement below threshold')
    status='ADVISORY_CONSENSUS' if not reasons and side in ('LONG','SHORT') else 'HOLD_INSUFFICIENT_EVIDENCE'
    agent_weights=tuple(AgentWeight(a,r,round(w,6),'USED',1,'Regime evidence weight adjusted for group dependence') for a,r,s,c,w,g in adjusted)
    return AdaptiveConsensus(side,round(agree,4),round(effective,4),round(mean_conf,4) if mean_conf is not None else None,conflict,status,agent_weights,tuple(reasons) or ('Consensus is advisory; it does not authorize trades.',))
