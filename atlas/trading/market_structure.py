"""Confirmed swing structure and sweep/extension filters. Pure OHLCV analysis."""
from __future__ import annotations
from math import isfinite


def _validate(highs, lows, closes, *, minimum=5):
    h=list(map(float,highs)); l=list(map(float,lows)); c=list(map(float,closes))
    if not (len(h)==len(l)==len(c)) or len(c)<minimum:
        raise ValueError("OHLC arrays must have equal lengths and sufficient bars")
    if not all(isfinite(x) and x>0 for x in h+l+c):
        raise ValueError("OHLC values must be finite and positive")
    if any(lo>hi for lo,hi in zip(l,h)) or any(cl<lo or cl>hi for cl,lo,hi in zip(c,l,h)):
        raise ValueError("Invalid OHLC bounds")
    return h,l,c


def confirmed_swings(highs, lows, closes, *, left=3, right=2):
    """Pivots are emitted only after right-side bars exist; equal highs/lows avoid duplicate pivots."""
    h,l,c=_validate(highs,lows,closes,minimum=left+right+1)
    if left<1 or right<1: raise ValueError("left/right must be >= 1")
    out=[]
    for i in range(left,len(c)-right):
        hi=h[i]; lo=l[i]
        if hi>max(h[i-left:i]) and hi>=max(h[i+1:i+right+1]):
            out.append({"index":i,"type":"HIGH","price":hi})
        if lo<min(l[i-left:i]) and lo<=min(l[i+1:i+right+1]):
            out.append({"index":i,"type":"LOW","price":lo})
    return sorted(out,key=lambda x:x["index"])


def classify_structure(swings):
    highs=[s["price"] for s in swings if s["type"]=="HIGH"]
    lows=[s["price"] for s in swings if s["type"]=="LOW"]
    if len(highs)<2 or len(lows)<2: return "UNCONFIRMED"
    hh=highs[-1]>highs[-2]; lh=highs[-1]<highs[-2]
    hl=lows[-1]>lows[-2]; ll=lows[-1]<lows[-2]
    if hh and hl:return "BULLISH_HH_HL"
    if lh and ll:return "BEARISH_LH_LL"
    if hh and ll:return "MIXED_EXPANSION"
    if lh and hl:return "MIXED_CONTRACTION"
    return "RANGE_OR_EQUAL"


def analyze_market_structure(highs,lows,closes,*,left=3,right=2,atr=None,extension_atr=2.5):
    h,l,c=_validate(highs,lows,closes,minimum=left+right+3)
    swings=confirmed_swings(h,l,c,left=left,right=right)
    highs_sw=[s for s in swings if s["type"]=="HIGH"]
    lows_sw=[s for s in swings if s["type"]=="LOW"]
    structure=classify_structure(swings)
    last=c[-1]; sweep_high=sweep_low=break_high=break_low=False
    prior_high=highs_sw[-1]["price"] if highs_sw else None
    prior_low=lows_sw[-1]["price"] if lows_sw else None
    # Last candle is evaluated against a swing confirmed before it, not against a pivot created by it.
    if prior_high is not None and highs_sw[-1]["index"]<len(c)-1:
        sweep_high=h[-1]>prior_high and last<prior_high
        break_high=last>prior_high
    if prior_low is not None and lows_sw[-1]["index"]<len(c)-1:
        sweep_low=l[-1]<prior_low and last>prior_low
        break_low=last<prior_low
    extension=None
    if atr is not None and isfinite(float(atr)) and float(atr)>0:
        # EMA21 computed from closes, without future values.
        alpha=2/22; ema=c[0]
        for x in c[1:]: ema=alpha*x+(1-alpha)*ema
        extension=abs(last-ema)/float(atr)
    late=extension is not None and extension>extension_atr
    return {"structure":structure,"swing_high":prior_high,"swing_low":prior_low,
            "sweep_high":bool(sweep_high),"sweep_low":bool(sweep_low),
            "break_high":bool(break_high),"break_low":bool(break_low),
            "extension_atr":round(extension,4) if extension is not None else None,
            "late_entry":bool(late),"swings":swings}
