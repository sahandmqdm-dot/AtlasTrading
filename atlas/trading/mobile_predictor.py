"""Explainable, read-only futures direction scoring for the Android dashboard."""
from math import isfinite
from statistics import fmean
from atlas.trading.signal_quality import classify_market_regime, assess_signal_quality
from atlas.trading.market_structure import analyze_market_structure
from atlas.agents.reason_engine import summarize_reasons


def _ema(values, period):
    alpha = 2.0 / (period + 1)
    result = fmean(values[:period])
    for v in values[period:]:
        result = alpha * v + (1.0 - alpha) * result
    return result



def predict_ohlcv(candles, *, threshold=2.25):
    """Score directional evidence. Confidence is a heuristic score, not probability."""
    if len(candles) < 60:
        raise ValueError("Predictor requires at least 60 candles")
    rows = sorted(candles, key=lambda x: x.timestamp)
    closes = [float(x.close) for x in rows]
    highs = [float(x.high) for x in rows]
    lows = [float(x.low) for x in rows]
    volumes = [float(x.volume) for x in rows]
    if not all(isfinite(v) and v > 0 for v in closes + highs + lows) or not all(isfinite(v) and v >= 0 for v in volumes):
        raise ValueError("Invalid OHLCV values")
    if any(h < max(o, c) or l > min(o, c) or h < l for h, l, o, c in zip(highs, lows, [float(x.open) for x in rows], closes, strict=True)):
        raise ValueError("Inconsistent candle OHLC")
    price = closes[-1]
    ema9, ema21 = _ema(closes[-60:], 9), _ema(closes[-60:], 21)
    m4, m12 = (price / closes[-5] - 1) * 100, (price / closes[-13] - 1) * 100
    changes = [b - a for a, b in zip(closes[-15:-1], closes[-14:], strict=True)]
    gains, losses = [max(v, 0) for v in changes], [max(-v, 0) for v in changes]
    avg_g, avg_l = fmean(gains), fmean(losses)
    rsi = 100 if avg_l == 0 and avg_g > 0 else (50 if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l))
    tr = [max(highs[i] - lows[i], abs(highs[i] - closes[i-1]), abs(lows[i] - closes[i-1])) for i in range(1, len(rows))]
    atr = fmean(tr[-14:])
    avg_vol = fmean(volumes[-21:-1])
    volume_ratio = volumes[-1] / avg_vol if avg_vol > 0 else 0.0
    scores = {"LONG": 0.0, "SHORT": 0.0}
    evidence = {"LONG": [], "SHORT": []}
    def add(side, points, reason):
        scores[side] += points
        evidence[side].append(reason)
    if ema9 > ema21: add("LONG", 1.0, "EMA9 above EMA21")
    elif ema9 < ema21: add("SHORT", 1.0, "EMA9 below EMA21")
    if price > ema9: add("LONG", 0.5, "price above EMA9")
    elif price < ema9: add("SHORT", 0.5, "price below EMA9")
    if m4 > 0.05: add("LONG", min(1.0, 0.5 + min(m4, 2) * 0.25), f"4-candle momentum +{m4:.2f}%")
    elif m4 < -0.05: add("SHORT", min(1.0, 0.5 + min(abs(m4), 2) * 0.25), f"4-candle momentum {m4:.2f}%")
    if m12 > 0.1: add("LONG", 0.75, f"12-candle momentum +{m12:.2f}%")
    elif m12 < -0.1: add("SHORT", 0.75, f"12-candle momentum {m12:.2f}%")
    if 52 <= rsi <= 70: add("LONG", 0.5, f"RSI supportive {rsi:.1f}")
    elif 30 <= rsi <= 48: add("SHORT", 0.5, f"RSI supportive {rsi:.1f}")
    if price > max(highs[-21:-1]): add("LONG", 1.0, "20-candle breakout")
    elif price < min(lows[-21:-1]): add("SHORT", 1.0, "20-candle breakdown")
    if volume_ratio >= 1.5:
        if closes[-1] > float(rows[-1].open): add("LONG", 0.5, f"volume confirmation {volume_ratio:.1f}x")
        elif closes[-1] < float(rows[-1].open): add("SHORT", 0.5, f"volume confirmation {volume_ratio:.1f}x")
    side = "WAIT"
    best = max(scores, key=scores.get)
    other = "SHORT" if best == "LONG" else "LONG"
    candidate = scores[best] >= threshold and scores[best] - scores[other] >= 0.75
    regime = classify_market_regime(closes, highs, lows, atr)
    structure = analyze_market_structure(highs, lows, closes, atr=atr)
    quality = None
    if candidate:
        momentum = m12
        breakout = price > max(highs[-21:-1]) if best == "LONG" else price < min(lows[-21:-1])
        trend_aligned = (best == "LONG" and ema9 > ema21 and price > ema9) or (best == "SHORT" and ema9 < ema21 and price < ema9)
        quality = assess_signal_quality(side=best, regime=regime["regime"], efficiency_ratio=regime["efficiency_ratio"], volatility_ratio=regime["volatility_ratio"], momentum_pct=momentum, rsi=rsi, volume_ratio=volume_ratio, breakout=breakout, trend_aligned=trend_aligned)
        structure_bonus = 0
        if best == "LONG" and structure["structure"] == "BULLISH_HH_HL":
            structure_bonus = 8
        elif best == "SHORT" and structure["structure"] == "BEARISH_LH_LL":
            structure_bonus = 8
        elif best == "LONG" and structure["structure"] == "BEARISH_LH_LL":
            structure_bonus = -10
        elif best == "SHORT" and structure["structure"] == "BULLISH_HH_HL":
            structure_bonus = -10
        quality["quality_score"] = max(0, min(100, quality["quality_score"] + structure_bonus))
        if structure_bonus:
            quality["reasons"].append(f"Market structure adjustment {structure_bonus:+d}")
        if structure["late_entry"]:
            quality["quality_score"] = max(0, quality["quality_score"] - 20)
            quality["reasons"].append("Late-entry extension penalty -20")
        grade_score=quality["quality_score"]
        quality["grade"]="A" if grade_score>=80 else "B" if grade_score>=70 else "C" if grade_score>=60 else "D" if grade_score>=45 else "F"
        quality["accepted"] = bool(quality["accepted"] and grade_score>=60 and not structure["late_entry"])
        if structure["late_entry"]: quality["reasons"].append("Late entry rejected")
        if quality["accepted"]:
            side = best
    confidence = min(85.0, 50.0 + max(0.0, scores[best] - threshold) * 10.0) if side != "WAIT" else 0.0
    stop = target = None
    if side == "LONG": stop, target = price - 1.8 * atr, price + 3.6 * atr
    if side == "SHORT": stop, target = price + 1.8 * atr, price - 3.6 * atr
    reason_messages = evidence[side] if side != "WAIT" else ["Directional score below threshold, quality gate rejected, or insufficient score separation"]
    reason_summary = summarize_reasons("MOMENTUM", side, reason_messages)
    return {"symbol": rows[-1].symbol, "timeframe": rows[-1].timeframe, "direction": side, "confidence_score": round(confidence, 1), "score_long": round(scores["LONG"], 2), "score_short": round(scores["SHORT"], 2), "entry_reference": price, "stop_loss": stop, "take_profit": target, "risk_reward": 2.0 if side != "WAIT" else None, "rsi14": round(rsi, 2), "momentum4_pct": round(m4, 4), "momentum12_pct": round(m12, 4), "atr_pct": round(atr / price * 100, 4), "volume_ratio": round(volume_ratio, 2), "market_regime": regime["regime"], "efficiency_ratio": regime["efficiency_ratio"], "volatility_ratio": regime["volatility_ratio"], "quality_score": quality["quality_score"] if quality else 0, "quality_grade": quality["grade"] if quality else "F", "quality_accepted": bool(quality and quality["accepted"]), "quality_reasons": quality["reasons"] if quality else ["No candidate passed initial score filter"], "market_structure": structure["structure"], "swing_high": structure["swing_high"], "swing_low": structure["swing_low"], "liquidity_sweep_high": structure["sweep_high"], "liquidity_sweep_low": structure["sweep_low"], "structure_break_high": structure["break_high"], "structure_break_low": structure["break_low"], "extension_atr": structure["extension_atr"], "late_entry": structure["late_entry"], "reasons": reason_messages, "reason_summary": reason_summary, "model_type": "transparent rule-based score; not calibrated probability", "read_only": True}


def classify_direction(prediction):
    side=prediction.get("direction", "WAIT")
    return side if side in ("LONG", "SHORT") else "NEUTRAL"

def confirm_multi_timeframe(results, *, entry_timeframe="15m", trend_timeframe="1h", macro_timeframe="4h"):
    """Fail-closed MTF gate. Missing/unavailable TF is never confirmation."""
    required=(entry_timeframe,trend_timeframe,macro_timeframe)
    missing=[tf for tf in required if tf not in results or results[tf].get("direction") not in ("LONG","SHORT","WAIT")]
    sides={tf:results.get(tf,{}).get("direction","UNAVAILABLE") for tf in required}
    if missing:
        return {"status":"BLOCKED","direction":"WAIT","confirmed":False,"missing_timeframes":missing,"directions":sides,"reason":"Missing or unavailable timeframe data"}
    entry,trend,macro=(sides[tf] for tf in required)
    if entry not in ("LONG","SHORT"):
        return {"status":"NO_ENTRY","direction":"WAIT","confirmed":False,"missing_timeframes":[],"directions":sides,"reason":"Entry timeframe has no directional signal"}
    if entry==trend==macro:
        return {"status":"CONFIRMED","direction":entry,"confirmed":True,"missing_timeframes":[],"directions":sides,"reason":"Entry, trend and macro directions align"}
    if entry==trend and macro==entry:
        return {"status":"CONFIRMED","direction":entry,"confirmed":True,"missing_timeframes":[],"directions":sides,"reason":"Entry, trend and macro directions align"}
    if entry==trend and macro=="WAIT":
        return {"status":"PARTIAL","direction":"WAIT","confirmed":False,"missing_timeframes":[],"directions":sides,"reason":"Macro timeframe is neutral; no full confirmation"}
    return {"status":"CONFLICT","direction":"WAIT","confirmed":False,"missing_timeframes":[],"directions":sides,"reason":"Timeframe directions conflict"}
