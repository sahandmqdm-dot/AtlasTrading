"""Causal OHLCV regime classifier. Uses closed bars only; advisory research output."""
from __future__ import annotations
from dataclasses import dataclass, asdict
from math import isfinite
from typing import Any
import pandas as pd


@dataclass(frozen=True, slots=True)
class CausalRegimeReport:
    regime: str
    confidence: float
    trend_direction: str
    adx: float
    atr_pct: float
    range_pct: float
    breakout_direction: str
    transition: bool
    bars_used: int
    closed_bars_only: bool = True
    advisory_only: bool = True
    notes: tuple[str, ...] = ()
    def to_dict(self) -> dict[str, Any]: return asdict(self)


def classify_closed_ohlcv(frame: pd.DataFrame, *, lookback: int = 20, breakout_buffer_atr: float = 0.15, high_vol_atr_pct: float = 3.0) -> CausalRegimeReport:
    if not isinstance(frame, pd.DataFrame) or not set(('high','low','close')).issubset(frame.columns):
        raise ValueError('OHLCV requires high, low, close columns')
    if isinstance(lookback,bool) or not isinstance(lookback,int) or lookback < 10: raise ValueError('lookback must be integer >=10')
    if any(isinstance(v,bool) or not isinstance(v,(int,float)) or not isfinite(float(v)) or v<0 for v in (breakout_buffer_atr,high_vol_atr_pct)): raise ValueError('thresholds must be finite non-negative numbers')
    x=frame[['high','low','close']].apply(pd.to_numeric,errors='coerce')
    if x.empty or x.isna().any().any() or not all(isfinite(float(v)) for v in x.to_numpy().ravel()): raise ValueError('OHLC contains missing/nonfinite data')
    if (x<=0).any().any() or (x.high<x.low).any() or (x.high<x.close).any() or (x.low>x.close).any(): raise ValueError('invalid OHLC relationship')
    if len(x)<max(lookback+2,60): raise ValueError('insufficient candles; minimum 60 and lookback+2 required')
    # Input contract: the caller must supply CLOSED candles and remove the current live bar.
    prev=x.iloc[:-1].copy(); cur=x.iloc[-1]
    close=prev.close; high=prev.high; low=prev.low
    tr=pd.concat([high-low,(high-close.shift(1)).abs(),(low-close.shift(1)).abs()],axis=1).max(axis=1)
    atr=tr.ewm(alpha=1/14,min_periods=14,adjust=False).mean()
    last_atr=float(atr.iloc[-1]); price=float(close.iloc[-1]); atr_pct=100*last_atr/price
    up=high.diff(); down=-low.diff()
    plus=up.where((up>down)&(up>0),0.0); minus=down.where((down>up)&(down>0),0.0)
    pdi=100*plus.ewm(alpha=1/14,min_periods=14,adjust=False).mean()/atr
    mdi=100*minus.ewm(alpha=1/14,min_periods=14,adjust=False).mean()/atr
    dx=100*(pdi-mdi).abs()/(pdi+mdi).replace(0,pd.NA)
    adx=float(dx.fillna(0).ewm(alpha=1/14,min_periods=14,adjust=False).mean().iloc[-1])
    direction='UP' if float(pdi.iloc[-1])>float(mdi.iloc[-1]) else 'DOWN' if float(mdi.iloc[-1])>float(pdi.iloc[-1]) else 'NONE'
    prior=prev.iloc[-lookback-1:-1]
    range_high=float(prior.high.max()); range_low=float(prior.low.min()); range_pct=100*(range_high-range_low)/price
    last_close=float(cur.close); buffer=last_atr*breakout_buffer_atr
    breakout='UP' if last_close>range_high+buffer else 'DOWN' if last_close<range_low-buffer else 'NONE'
    # Conservative priority: extreme volatility > confirmed breakout > trend > range.
    regime='HIGH_VOLATILITY' if atr_pct>=high_vol_atr_pct else 'BREAKOUT' if breakout!='NONE' else 'TREND' if adx>=25 and direction!='NONE' else 'RANGE'
    # Transition proxy: disagreement between current structural breakout and trend direction.
    transition=(breakout!='NONE' and direction not in ('NONE',breakout)) or (adx>=20 and adx<25)
    if transition: regime='TRANSITION'
    confidence=min(0.95,max(0.05,0.35+(min(adx,50)/50)*0.25+(0.2 if breakout!='NONE' else 0)+(0.1 if atr_pct>=high_vol_atr_pct else 0)-(0.15 if transition else 0)))
    return CausalRegimeReport(regime,round(confidence,3),direction,round(adx,3),round(atr_pct,5),round(range_pct,5),breakout,transition,len(prev),notes=('Causal rolling features; caller must pass closed candles only. Last row excluded from indicator calculations; its close used for breakout confirmation.',))
