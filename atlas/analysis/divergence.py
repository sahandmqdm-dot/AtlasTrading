"""Non-repainting RSI divergence detection using confirmed pivots only."""
from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import Any
import pandas as pd

@dataclass(frozen=True, slots=True)
class Divergence:
    kind: str
    price_pivots: tuple[tuple[int,float], ...]
    rsi_pivots: tuple[tuple[int,float], ...]
    confirmation_index: int
    advisory_only: bool=True
    def to_dict(self)->dict[str,Any]: return asdict(self)

def _pivots(values: list[float], left: int, right: int) -> list[tuple[int,float]]:
    out=[]
    for i in range(left,len(values)-right):
        window=values[i-left:i+right+1]
        if values[i]==max(window) and values[i]>max(window[:left]+window[left+1:]): out.append((i,values[i]))
        elif values[i]==min(window) and values[i]<min(window[:left]+window[left+1:]): out.append((i,values[i]))
    return out

def calculate_rsi_series(close: pd.Series, period: int=14) -> pd.Series:
    """Return causal Wilder-smoothed RSI series for divergence research."""
    if not isinstance(close,pd.Series) or period<2:
        raise ValueError('close Series and period >= 2 required')
    values=pd.to_numeric(close,errors='coerce')
    if values.isna().any() or not values.map(lambda x: float(x)>0).all():
        raise ValueError('close values must be finite and positive')
    delta=values.diff(); gain=delta.clip(lower=0); loss=-delta.clip(upper=0)
    ag=gain.ewm(alpha=1/period,min_periods=period,adjust=False).mean()
    al=loss.ewm(alpha=1/period,min_periods=period,adjust=False).mean()
    rs=ag/al.replace(0,pd.NA); rsi=100-(100/(1+rs))
    rsi=rsi.mask((al==0)&(ag>0),100.0).mask((ag==0)&(al>0),0.0).mask((ag==0)&(al==0),50.0)
    return rsi

def detect_rsi_divergence(candles: pd.DataFrame, rsi: pd.Series, *, left:int=3, right:int=3, max_gap:int=30)->tuple[Divergence,...]:
    if not isinstance(candles,pd.DataFrame) or not {'high','low','close'}.issubset(candles.columns): raise ValueError('candles must include high, low, close')
    if not isinstance(rsi,pd.Series) or len(rsi)!=len(candles): raise ValueError('RSI series must align with candles')
    if left<1 or right<1 or max_gap<1: raise ValueError('pivot controls must be positive')
    frame=candles[['high','low','close']].apply(pd.to_numeric,errors='coerce')
    if frame.isna().any().any() or rsi.isna().any() or not rsi.map(lambda x: 0<=float(x)<=100).all(): raise ValueError('invalid price/RSI input')
    hi=_pivots(frame.high.tolist(),left,right); lo=_pivots(frame.low.tolist(),left,right)
    rh=_pivots(rsi.astype(float).tolist(),left,right); rl=_pivots(rsi.astype(float).tolist(),left,right)
    found=[]
    for p1,p2 in zip(lo[:-1],lo[1:]):
        if p2[0]-p1[0]>max_gap: continue
        a=[x for x in rl if p1[0]-left<=x[0]<=p1[0]+right]; b=[x for x in rl if p2[0]-left<=x[0]<=p2[0]+right]
        if a and b and p2[1]<p1[1] and b[-1][1]>a[-1][1]: found.append(Divergence('BULLISH_REGULAR',(p1,p2),(a[-1],b[-1]),p2[0]+right))
        if a and b and p2[1]>p1[1] and b[-1][1]<a[-1][1]: found.append(Divergence('BULLISH_HIDDEN',(p1,p2),(a[-1],b[-1]),p2[0]+right))
    for p1,p2 in zip(hi[:-1],hi[1:]):
        if p2[0]-p1[0]>max_gap: continue
        a=[x for x in rh if p1[0]-left<=x[0]<=p1[0]+right]; b=[x for x in rh if p2[0]-left<=x[0]<=p2[0]+right]
        if a and b and p2[1]>p1[1] and b[-1][1]<a[-1][1]: found.append(Divergence('BEARISH_REGULAR',(p1,p2),(a[-1],b[-1]),p2[0]+right))
        if a and b and p2[1]<p1[1] and b[-1][1]>a[-1][1]: found.append(Divergence('BEARISH_HIDDEN',(p1,p2),(a[-1],b[-1]),p2[0]+right))
    return tuple(sorted(found,key=lambda d:d.confirmation_index))
