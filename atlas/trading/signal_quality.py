"""Independent quality filters for heuristic futures predictions; never a probability."""
from math import isfinite
from statistics import fmean

def classify_market_regime(closes, highs, lows, atr, *, lookback=20):
    n=min(lookback,len(closes))
    c=list(map(float,closes[-n:])); h=list(map(float,highs[-n:])); l=list(map(float,lows[-n:]))
    if len(c)<10 or c[-1]<=0 or atr<=0: return {"regime":"UNKNOWN","efficiency_ratio":None,"atr_pct":None,"volatility_ratio":None}
    path=sum(abs(c[i]-c[i-1]) for i in range(1,len(c)))
    er=abs(c[-1]-c[0])/path if path>0 else 0.0
    atr_pct=atr/c[-1]*100
    trs=[]
    for i in range(1,len(c)):
        trs.append(max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])))
    recent=fmean(trs[-5:]) if trs else atr
    baseline=fmean(trs[:-5]) if len(trs)>5 else atr
    vol_ratio=recent/baseline if baseline>0 else 1.0
    if vol_ratio>=1.8: regime="VOLATILITY_EXPANSION"
    elif er>=0.32: regime="TREND"
    elif er<=0.18: regime="RANGE"
    else: regime="TRANSITION"
    return {"regime":regime,"efficiency_ratio":round(er,4),"atr_pct":round(atr_pct,4),"volatility_ratio":round(vol_ratio,3)}

def assess_signal_quality(*, side, regime, efficiency_ratio, volatility_ratio, momentum_pct, rsi, volume_ratio, breakout, trend_aligned):
    if side not in ("LONG","SHORT"):
        return {"quality_score":0,"grade":"F","accepted":False,"reasons":["No directional candidate"]}
    score=0; reasons=[]
    if trend_aligned: score+=25; reasons.append("Trend alignment +25")
    else: reasons.append("Trend alignment absent")
    if efficiency_ratio is not None and efficiency_ratio>=0.30: score+=20; reasons.append("Directional efficiency +20")
    elif efficiency_ratio is not None and efficiency_ratio>=0.20: score+=10; reasons.append("Moderate efficiency +10")
    if (side=="LONG" and momentum_pct>0) or (side=="SHORT" and momentum_pct<0): score+=15; reasons.append("Momentum aligned +15")
    if (side=="LONG" and 50<=rsi<=72) or (side=="SHORT" and 28<=rsi<=50): score+=10; reasons.append("RSI supportive +10")
    if volume_ratio>=1.5: score+=15; reasons.append("Volume expansion +15")
    elif volume_ratio>=1.1: score+=8; reasons.append("Moderate volume +8")
    if breakout: score+=10; reasons.append("Structure breakout +10")
    if volatility_ratio is not None and 0.65<=volatility_ratio<=1.8: score+=5; reasons.append("Volatility stable +5")
    elif volatility_ratio is not None and volatility_ratio>2.5: score-=10; reasons.append("Extreme volatility penalty -10")
    if regime=="RANGE" and not (breakout and volume_ratio>=1.5): score-=25; reasons.append("Range without strong breakout penalty -25")
    score=max(0,min(100,score))
    # Only clearly defined regimes can pass the base gate. Unknown data is fail-closed.
    accepted=score>=60 and regime in ("TREND","TRANSITION") and not (regime=="VOLATILITY_EXPANSION" and volatility_ratio is not None and volatility_ratio>2.5)
    grade="A" if score>=80 else "B" if score>=70 else "C" if score>=60 else "D" if score>=45 else "F"
    if not accepted: reasons.append("Quality gate rejected candidate")
    return {"quality_score":score,"grade":grade,"accepted":accepted,"reasons":reasons}
