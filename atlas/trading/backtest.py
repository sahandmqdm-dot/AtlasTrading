"""Leakage-conscious walk-forward backtest for the transparent mobile predictor.

Signals are computed from bars ending before the entry bar. Entry is next bar's
open, brackets are shifted to the actual simulated entry, intrabar SL/TP collisions
are marked ambiguous and excluded from performance, and trading costs are applied.
This is research tooling, not evidence of predictive edge.
"""
from __future__ import annotations
from math import isfinite
from statistics import fmean
import re


def _estimated_funding_cost_r(side, entry, risk, periods, funding_bps_per_8h):
    """Signed estimated funding in R: positive rates debit longs and credit shorts."""
    if side not in ("LONG", "SHORT"):
        raise ValueError("side must be LONG or SHORT")
    values = (entry, risk, periods, funding_bps_per_8h)
    if not all(isfinite(float(value)) for value in values):
        raise ValueError("Funding inputs must be finite")
    if entry <= 0 or risk <= 0 or periods < 0:
        raise ValueError("entry/risk must be positive and periods non-negative")
    side_sign = 1.0 if side == "LONG" else -1.0
    return float(entry) * float(funding_bps_per_8h) / 10000.0 * float(periods) * side_sign / float(risk)


def _timeframe_seconds(value):
    """Parse exchange timeframe strings; reject unsupported values instead of guessing."""
    m=re.fullmatch(r"(\d+)([mhdw])", str(value).strip().lower())
    if not m: raise ValueError(f"Unsupported candle timeframe: {value!r}")
    n=int(m.group(1)); unit=m.group(2)
    scale={"m":60,"h":3600,"d":86400,"w":604800}[unit]
    if n<1: raise ValueError("Timeframe value must be positive")
    return n*scale
from atlas.trading.mobile_predictor import predict_ohlcv


def walk_forward_backtest(candles, *, warmup=60, horizon=32, fee_bps=5.0,
                         slippage_bps=2.0, funding_bps_per_8h=1.0,
                         threshold=2.25):
    rows = list(candles)
    if any(c.timestamp.tzinfo is None or c.timestamp.utcoffset() is None for c in rows):
        raise ValueError("Candle timestamps must be timezone-aware")
    if len({c.timestamp for c in rows}) != len(rows):
        raise ValueError("Duplicate candle timestamps are not permitted")
    rows.sort(key=lambda c: c.timestamp)
    if any(not all(isfinite(float(v)) and float(v)>0 for v in (c.open,c.high,c.low,c.close)) or not isfinite(float(c.volume)) or float(c.volume)<0 for c in rows):
        raise ValueError("Candle values must be finite with positive prices and non-negative volume")
    if any(float(c.high) < max(float(c.open), float(c.close)) or float(c.low) > min(float(c.open), float(c.close)) or float(c.high) < float(c.low) for c in rows):
        raise ValueError("Invalid candle OHLC bounds")
    if len(rows) <= warmup + 1:
        raise ValueError("Not enough candles for warmup and forward evaluation")
    if isinstance(warmup,bool) or not isinstance(warmup,int) or warmup < 60 or isinstance(horizon,bool) or not isinstance(horizon,int) or horizon < 1:
        raise ValueError("warmup must be >=60 and horizon must be a positive integer")
    costs = (fee_bps, slippage_bps, funding_bps_per_8h)
    if not all(isfinite(float(x)) and float(x) >= 0 for x in costs):
        raise ValueError("Costs must be finite and non-negative")
    trades=[]; ambiguous=0; skipped=0
    i=warmup
    while i < len(rows)-1:
        history=rows[:i]
        try:
            pred=predict_ohlcv(history, threshold=threshold)
        except (ValueError, ArithmeticError):
            skipped+=1; i+=1; continue
        side=pred.get("direction")
        if side not in ("LONG","SHORT"):
            i+=1; continue
        signal_close=float(history[-1].close)
        stop_signal=pred.get("stop_loss"); target_signal=pred.get("take_profit")
        if not stop_signal or not target_signal or signal_close<=0:
            skipped+=1; i+=1; continue
        risk=abs(signal_close-float(stop_signal))
        if not isfinite(risk) or risk<=0:
            skipped+=1; i+=1; continue
        entry_bar=rows[i]
        entry=float(entry_bar.open)
        if not isfinite(entry) or entry<=0:
            skipped+=1; i+=1; continue
        stop=entry-risk
        target=entry+2*risk
        if side=="SHORT": stop,target=entry+risk,entry-2*risk
        # Costs are charged on entry and exit; funding is a conservative
        # per-8-hour estimate for each held candle (not exchange-specific).
        resolved=None; exit_price=None; exit_index=None; hold=0
        end=min(len(rows),i+horizon)
        for j in range(i,end):
            b=rows[j]; hi=float(b.high); lo=float(b.low)
            sl=(lo<=stop and side=="LONG") or (hi>=stop and side=="SHORT")
            tp=(hi>=target and side=="LONG") or (lo<=target and side=="SHORT")
            if sl and tp:
                resolved="AMBIGUOUS"; ambiguous+=1; exit_index=j; break
            if sl:
                # Gap-through-stop: fill at candle open if worse than stop, not at the idealized stop price.
                op=float(b.open)
                exit_price=min(stop,op) if side=="LONG" else max(stop,op)
                resolved="LOSS"; exit_index=j; break
            if tp:
                resolved="WIN"; exit_price=target; exit_index=j; break
            hold+=1
        if resolved is None:
            resolved="TIME_EXIT"; exit_index=end-1; exit_price=float(rows[exit_index].close)
        if resolved=="AMBIGUOUS":
            i=max(i+1,exit_index+1); continue
        gross_r=((exit_price-entry)/risk if side=="LONG" else (entry-exit_price)/risk)
        held=max(1,hold if resolved=="TIME_EXIT" else hold+1)
        bar_seconds=_timeframe_seconds(entry_bar.timeframe)
        funding_periods=held*bar_seconds/28800.0
        execution_cost_r = 2 * (fee_bps + slippage_bps) / 10000 * entry / risk
        funding_cost_r = _estimated_funding_cost_r(side, entry, risk, funding_periods, funding_bps_per_8h)
        total_cost_r = execution_cost_r + funding_cost_r
        net_r = gross_r - total_cost_r
        trades.append({"side":side,"entry_index":i,"exit_index":exit_index,"gross_r":gross_r,
                      "execution_cost_r":execution_cost_r,"funding_cost_r":funding_cost_r,
                      "cost_r":total_cost_r,"net_r":net_r,"outcome":resolved,"hold_bars":held,
                      "quality_score":pred.get("quality_score",0),"regime":pred.get("market_regime")})
        i=max(i+1,exit_index+1)
    net=[t["net_r"] for t in trades]
    wins=[x for x in net if x>0]; losses=[x for x in net if x<0]
    pf=sum(wins)/abs(sum(losses)) if losses and sum(losses)!=0 else None
    # Equity curve in R units, sequential trade returns; drawdown is peak-to-trough.
    eq=peak=0.0; max_dd=0.0
    for r in net:
        eq+=r; peak=max(peak,eq); max_dd=min(max_dd,eq-peak)
    return {"trade_count":len(trades),"ambiguous_count":ambiguous,"skipped_count":skipped,
            "win_rate_pct":round(len(wins)/len(net)*100,2) if net else None,
            "expectancy_net_r":round(fmean(net),5) if net else None,
            "profit_factor_net":round(sum(wins)/abs(sum(losses)),4) if losses and sum(losses)!=0 else None,
            "max_drawdown_r":round(max_dd,4),"total_net_r":round(sum(net),4),
            "cost_assumptions":{"fee_bps_per_side":fee_bps,"slippage_bps_per_side":slippage_bps,
                               "funding_bps_per_8h":funding_bps_per_8h,
                               "funding_sign_convention":"positive_rate_debits_longs_credits_shorts",
                               "funding_timeframe_basis":"candle duration parsed from OHLCV timeframe"},
            "trades":trades,"method":"walk-forward; signal from prior bars; next-open entry; conservative ambiguous bars excluded",
            "research_warning":"Small sample, costs/funding are estimates, and predictor thresholds are not calibrated. This is not proof of edge."}
