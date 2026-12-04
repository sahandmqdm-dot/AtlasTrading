"""Independent, deterministic OHLC indicator toolkit (research-only)."""
from __future__ import annotations
from dataclasses import dataclass, asdict
from math import isfinite
from typing import Any
import pandas as pd


@dataclass(frozen=True, slots=True)
class IndicatorSnapshot:
    rsi_7: float
    rsi_14: float
    rsi_21: float
    macd: float
    macd_signal: float
    macd_histogram: float
    adx_14: float
    plus_di_14: float
    minus_di_14: float
    atr_14: float
    atr_pct: float
    momentum_regime: str
    trend_strength: str
    volatility_regime: str
    advisory_only: bool = True
    def to_dict(self) -> dict[str, Any]: return asdict(self)


def _validate(frame: pd.DataFrame) -> pd.DataFrame:
    if not isinstance(frame, pd.DataFrame) or not {'high','low','close'}.issubset(frame.columns):
        raise ValueError('candles must be DataFrame with high, low, close')
    x=frame[['high','low','close']].apply(pd.to_numeric, errors='coerce')
    if x.isna().any().any() or not all(isfinite(float(v)) for v in x.to_numpy().ravel()):
        raise ValueError('OHLC values must be finite numeric')
    if (x<=0).any().any() or (x.high<x.low).any() or (x.high<x.close).any() or (x.low>x.close).any():
        raise ValueError('invalid OHLC relationships')
    if len(x)<60: raise ValueError('at least 60 candles required for indicator suite')
    return x.astype(float)


def _wilder(values: pd.Series, period: int) -> pd.Series:
    # Wilder smoothing (recursive alpha=1/period); deterministic and causal.
    return values.ewm(alpha=1/period, min_periods=period, adjust=False).mean()


def _rsi(close: pd.Series, period: int) -> float:
    delta=close.diff(); gain=delta.clip(lower=0); loss=-delta.clip(upper=0)
    ag=_wilder(gain,period); al=_wilder(loss,period)
    last_g=float(ag.iloc[-1]); last_l=float(al.iloc[-1])
    if last_l==0: return 100.0 if last_g>0 else 50.0
    if last_g==0: return 0.0
    return 100-(100/(1+last_g/last_l))


def _atr(frame: pd.DataFrame, period: int=14) -> pd.Series:
    prev=frame.close.shift(1)
    tr=pd.concat([frame.high-frame.low,(frame.high-prev).abs(),(frame.low-prev).abs()],axis=1).max(axis=1)
    return _wilder(tr,period)


def _adx(frame: pd.DataFrame, period: int=14) -> tuple[float,float,float]:
    up=frame.high.diff(); down=-frame.low.diff()
    plus=up.where((up>down)& (up>0),0.0); minus=down.where((down>up)&(down>0),0.0)
    atr=_atr(frame,period).replace(0,pd.NA)
    pdi=100*_wilder(plus,period)/atr; mdi=100*_wilder(minus,period)/atr
    dx=100*(pdi-mdi).abs()/(pdi+mdi).replace(0,pd.NA)
    adx=_wilder(dx.fillna(0.0),period)
    return float(adx.iloc[-1]),float(pdi.iloc[-1]),float(mdi.iloc[-1])


def analyze_indicators(candles: pd.DataFrame) -> IndicatorSnapshot:
    """Compute RSI, MACD, ADX/DIs, ATR using input candles only; no signal execution."""
    x=_validate(candles); close=x.close
    r7,r14,r21=(_rsi(close,p) for p in (7,14,21))
    ema12=close.ewm(span=12,adjust=False).mean(); ema26=close.ewm(span=26,adjust=False).mean()
    line=ema12-ema26; sig=line.ewm(span=9,adjust=False).mean()
    adx,pdi,mdi=_adx(x,14); atr=float(_atr(x,14).iloc[-1]); price=float(close.iloc[-1]); atr_pct=atr/price*100
    momentum='BULLISH' if r14>=60 else 'BEARISH' if r14<=40 else 'NEUTRAL'
    trend='STRONG' if adx>=25 else 'WEAK_OR_RANGE'
    volatility='HIGH' if atr_pct>=3 else 'ELEVATED' if atr_pct>=1.5 else 'NORMAL'
    return IndicatorSnapshot(r7,r14,r21,float(line.iloc[-1]),float(sig.iloc[-1]),float(line.iloc[-1]-sig.iloc[-1]),adx,pdi,mdi,atr,atr_pct,momentum,trend,volatility)
