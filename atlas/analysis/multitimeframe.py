"""Conservative multi-timeframe agreement analysis; no order permissions."""
from __future__ import annotations
from dataclasses import dataclass,asdict
from typing import Any
@dataclass(frozen=True,slots=True)
class MultiTimeframeSnapshot:
    bias:str
    alignment:str
    score:int
    votes:dict[str,str]
    blockers:tuple[str,...]
    advisory_only:bool=True
    def to_dict(self)->dict[str,Any]: return asdict(self)

def evaluate_timeframes(votes:dict[str,str])->MultiTimeframeSnapshot:
    allowed={'BULLISH','BEARISH','NEUTRAL'}
    if not isinstance(votes,dict) or not votes: raise ValueError('votes mapping required')
    if any(tf not in {'5m','15m','1h','4h','1d'} for tf in votes): raise ValueError('unsupported timeframe')
    if any(v not in allowed for v in votes.values()): raise ValueError('invalid vote')
    weights={'5m':1,'15m':2,'1h':3,'4h':4,'1d':5}
    score=sum(weights[tf]*(1 if v=='BULLISH' else -1 if v=='BEARISH' else 0) for tf,v in votes.items())
    total=sum(weights[tf] for tf in votes)
    bias='LONG_BIAS' if score>=total*.35 else 'SHORT_BIAS' if score<=-total*.35 else 'NO_CLEAR_EDGE'
    higher=[v for tf,v in votes.items() if tf in {'1h','4h','1d'}]
    lower=[v for tf,v in votes.items() if tf in {'5m','15m'}]
    blockers=[]
    if higher and lower and any(v in {'BULLISH','BEARISH'} for v in higher) and any(v in {'BULLISH','BEARISH'} for v in lower) and not set(higher)&set(lower): blockers.append('lower timeframe conflicts with higher timeframe')
    alignment='ALIGNED' if len(set(votes.values())-{'NEUTRAL'})<=1 and not blockers else 'CONFLICT' if blockers or len(set(votes.values())-{'NEUTRAL'})>1 else 'PARTIAL'
    return MultiTimeframeSnapshot(bias,alignment,score,votes,tuple(blockers))
