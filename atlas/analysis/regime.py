"""Transparent, rule-based market regime labeling; no trained model or predictive claim."""
from __future__ import annotations
from dataclasses import dataclass
from math import isfinite

@dataclass(frozen=True, slots=True)
class Regime:
    label: str
    confidence: float
    reasons: tuple[str,...]

def classify_regime(*, ema_fast: float, ema_slow: float, atr_pct: float,
                    trend_strength: float, volume_ratio: float, adx: float | None = None) -> Regime:
    values=(ema_fast,ema_slow,atr_pct,trend_strength,volume_ratio)
    if not all(isfinite(v) for v in values) or (adx is not None and not isfinite(adx)):
        return Regime("unknown",0,("non-finite input",))
    if atr_pct<0 or trend_strength<0 or volume_ratio<0 or (adx is not None and adx<0):
        return Regime("unknown",0,("negative metric rejected",))
    trend_ok=(adx is None or adx>=20) and trend_strength>=0.15
    if atr_pct>=5: label="high_volatility"
    elif trend_ok and ema_fast>ema_slow: label="trend_up"
    elif trend_ok and ema_fast<ema_slow: label="trend_down"
    elif atr_pct<0.8 and volume_ratio<0.8: label="low_activity"
    else: label="range_or_transition"
    confidence=min(1.0,0.35+trend_strength+min(volume_ratio,2.0)*0.1)
    return Regime(label,confidence,(f"trend_strength={trend_strength:.3f}",f"atr_pct={atr_pct:.3f}",f"volume_ratio={volume_ratio:.3f}"))
