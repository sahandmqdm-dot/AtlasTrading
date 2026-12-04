"""Historical A/B/C simulator for ICT, ICT+VWAP and ICT+VWAP+RSI.

Research-only. Signals use completed bars strictly before next-open entry. Stops
are ATR-based and all variants share identical execution/cost assumptions.
"""
from __future__ import annotations

from math import isfinite
from statistics import fmean
from datetime import datetime

import pandas as pd

from atlas.analysis.indicators import analyze_indicators, _atr as _indicator_atr
from atlas.analysis.regime import classify_regime

from atlas.research.ict_vwap_rsi import evaluate_ict_vwap_rsi_series
from atlas.trading.backtest import _timeframe_seconds, _estimated_funding_cost_r


def _atr(rows, end, period=14):
    start = max(1, end - period)
    ranges = []
    for i in range(start, end):
        high, low, prev = float(rows[i].high), float(rows[i].low), float(rows[i - 1].close)
        ranges.append(max(high - low, abs(high - prev), abs(low - prev)))
    return fmean(ranges) if ranges else 0.0


def _normalize_funding_events(funding_rate_by_timestamp):
    events = []
    for raw_timestamp, raw_rate in (funding_rate_by_timestamp or {}).items():
        timestamp = datetime.fromisoformat(raw_timestamp)
        rate = float(raw_rate)
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("Funding settlement timestamps must be timezone-aware")
        if not isfinite(rate):
            raise ValueError("Funding settlement rates must be finite")
        events.append((timestamp, rate))
    events.sort(key=lambda item: item[0])
    if len({item[0] for item in events}) != len(events):
        raise ValueError("Duplicate funding settlement timestamps")
    return events


def _normalize_spread_snapshots(snapshots):
    normalized = []
    for row in snapshots:
        timestamp = row["timestamp"]
        spread = float(row["spread_bps"])
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("Spread snapshot timestamps must be timezone-aware")
        if not isfinite(spread) or spread <= 0:
            raise ValueError("Spread snapshots must contain finite positive spread_bps")
        normalized.append((timestamp, spread))
    normalized.sort(key=lambda item: item[0])
    if len({item[0] for item in normalized}) != len(normalized):
        raise ValueError("Duplicate spread snapshot timestamps")
    return normalized


def _spread_at(timestamp, snapshots, max_age_seconds):
    eligible = [(ts, spread) for ts, spread in snapshots if ts <= timestamp]
    if not eligible:
        raise ValueError(f"No prior order-book spread snapshot for {timestamp.isoformat()}")
    observed_at, spread = eligible[-1]
    age = (timestamp - observed_at).total_seconds()
    if age < 0 or age > max_age_seconds:
        raise ValueError(f"Order-book spread snapshot stale by {age:.1f}s at {timestamp.isoformat()}")
    return spread


def _realized_funding_cost_r(side, entry, risk, entry_time, exit_time, funding_events):
    if risk <= 0 or not isfinite(risk):
        raise ValueError("risk must be finite and positive")
    sign = 1.0 if side == "LONG" else -1.0
    return sum(entry * rate * sign / risk for timestamp, rate in funding_events
               if entry_time < timestamp <= exit_time)



def _regime_at(rows, end, cache):
    """Classify the last completed bar using only rows[:end]; cache by bar index."""
    if end in cache:
        return cache[end]
    history = rows[:end]
    if len(history) < 60:
        result = {"regime": "UNKNOWN", "confidence": 0.0, "trend_direction": "UNDEFINED", "volatility": "UNKNOWN"}
    else:
        frame = pd.DataFrame({
            "high": [float(row.high) for row in history],
            "low": [float(row.low) for row in history],
            "close": [float(row.close) for row in history],
        })
        indicators = analyze_indicators(frame)
        atr_pct = (_indicator_atr(frame, 14) / frame["close"] * 100.0).dropna().tail(20)
        snapshot = classify_regime(indicators, atr_pct_history=tuple(float(v) for v in atr_pct))
        result = {
            "regime": snapshot.regime,
            "confidence": snapshot.confidence,
            "trend_direction": snapshot.trend_direction,
            "volatility": snapshot.volatility,
        }
    cache[end] = result
    return result


def _regime_breakdown(trades, minimum_samples=20):
    grouped = {}
    for trade in trades:
        grouped.setdefault(trade.get("market_regime", "UNKNOWN"), []).append(float(trade["net_r"]))
    output = {}
    for regime, values in sorted(grouped.items()):
        wins = [value for value in values if value > 0]
        losses = [value for value in values if value < 0]
        enough = len(values) >= minimum_samples
        output[regime] = {
            "trade_count": len(values),
            "expectancy_net_r": round(fmean(values), 5),
            "profit_factor_net": round(sum(wins) / abs(sum(losses)), 4) if losses and sum(losses) else None,
            "total_net_r": round(sum(values), 4),
            "minimum_sample_met": enough,
            "warning": None if enough else f"Descriptive only: fewer than {minimum_samples} trades",
        }
    return output


def _simulate_variant(rows, evidence_by_index, *, variant, warmup, horizon, fee_bps, slippage_bps,
                      funding_bps_per_8h, funding_events=None, spread_snapshots=None,
                      max_spread_age_seconds=60, regime_cache=None):
    trades, ambiguous, skipped = [], 0, 0
    regime_cache = regime_cache if regime_cache is not None else {}
    i = warmup
    while i < len(rows) - 1:
        history = rows[:i]
        evidence = evidence_by_index[i]
        if evidence is None:
            skipped += 1
            i += 1
            continue

        # Variant A: ICT structure only. Variant B adds VWAP location.
        # Variant C adds the RSI band. All use the exact same ICT evidence.
        if evidence.sweep == "SELL_SIDE" and evidence.market_structure_shift and evidence.fair_value_gap == "BULLISH":
            side = "LONG"
        elif evidence.sweep == "BUY_SIDE" and evidence.market_structure_shift and evidence.fair_value_gap == "BEARISH":
            side = "SHORT"
        else:
            i += 1
            continue
        if variant in {"B", "C"}:
            if (side == "LONG" and evidence.vwap_position != "ABOVE") or (side == "SHORT" and evidence.vwap_position != "BELOW"):
                i += 1
                continue
        if variant == "C":
            rsi = evidence.rsi
            if rsi is None or (side == "LONG" and not 50.0 <= rsi <= 70.0) or (side == "SHORT" and not 30.0 <= rsi <= 50.0):
                i += 1
                continue

        risk = _atr(history, len(history))
        if not isfinite(risk) or risk <= 0:
            skipped += 1
            i += 1
            continue
        entry_bar = rows[i]
        entry = float(entry_bar.open)
        if not isfinite(entry) or entry <= 0:
            skipped += 1
            i += 1
            continue
        stop = entry - risk if side == "LONG" else entry + risk
        target = entry + 2 * risk if side == "LONG" else entry - 2 * risk
        resolved = None
        exit_price = None
        exit_index = None
        held = 0
        end = min(len(rows), i + horizon)
        for j in range(i, end):
            bar = rows[j]
            high, low = float(bar.high), float(bar.low)
            hit_stop = low <= stop if side == "LONG" else high >= stop
            hit_target = high >= target if side == "LONG" else low <= target
            if hit_stop and hit_target:
                resolved = "AMBIGUOUS"
                ambiguous += 1
                exit_index = j
                break
            if hit_stop:
                op = float(bar.open)
                exit_price = min(stop, op) if side == "LONG" else max(stop, op)
                resolved, exit_index = "LOSS", j
                break
            if hit_target:
                exit_price = target
                resolved, exit_index = "WIN", j
                break
            held += 1
        if resolved == "AMBIGUOUS":
            i = max(i + 1, exit_index + 1)
            continue
        if resolved is None:
            resolved, exit_index = "TIME_EXIT", end - 1
            exit_price = float(rows[exit_index].close)
        gross_r = (exit_price - entry) / risk if side == "LONG" else (entry - exit_price) / risk
        held_bars = max(1, held if resolved == "TIME_EXIT" else held + 1)
        periods = held_bars * _timeframe_seconds(entry_bar.timeframe) / 28800.0
        execution_cost_r = 2 * (fee_bps + slippage_bps) / 10000 * entry / risk
        if funding_events is None:
            funding_cost_r = _estimated_funding_cost_r(side, entry, risk, periods, funding_bps_per_8h)
            funding_event_count = None
        else:
            trade_events = [(ts, rate) for ts, rate in funding_events
                            if entry_bar.timestamp < ts <= rows[exit_index].timestamp]
            funding_cost_r = _realized_funding_cost_r(
                side, entry, risk, entry_bar.timestamp, rows[exit_index].timestamp, trade_events
            )
            funding_event_count = len(trade_events)
        if spread_snapshots is None:
            spread_cost_r = 0.0
            entry_spread_bps = exit_spread_bps = None
        else:
            entry_spread_bps = _spread_at(entry_bar.timestamp, spread_snapshots, max_spread_age_seconds)
            exit_spread_bps = _spread_at(rows[exit_index].timestamp, spread_snapshots, max_spread_age_seconds)
            # Marketable execution crosses half the quoted spread on each side.
            spread_cost_r = (entry * entry_spread_bps / 2 + exit_price * exit_spread_bps / 2) / 10000 / risk
        cost_r = execution_cost_r + funding_cost_r + spread_cost_r
        regime = _regime_at(rows, i, regime_cache)
        trades.append({"side": side, "entry_index": i, "exit_index": exit_index,
                       "market_regime": regime["regime"], "regime_confidence": regime["confidence"],
                       "regime_trend_direction": regime["trend_direction"], "regime_volatility": regime["volatility"],
                       "gross_r": gross_r, "execution_cost_r": execution_cost_r,
                       "spread_cost_r": spread_cost_r, "entry_spread_bps": entry_spread_bps,
                       "exit_spread_bps": exit_spread_bps,
                       "funding_cost_r": funding_cost_r, "funding_event_count": funding_event_count,
                       "cost_r": cost_r, "net_r": gross_r - cost_r,
                       "outcome": resolved, "hold_bars": held_bars,
                       "sweep": evidence.sweep, "fvg": evidence.fair_value_gap,
                       "vwap_position": evidence.vwap_position, "rsi": evidence.rsi})
        i = max(i + 1, exit_index + 1)

    net = [float(t["net_r"]) for t in trades]
    wins = [x for x in net if x > 0]
    losses = [x for x in net if x < 0]
    equity = peak = max_dd = 0.0
    for value in net:
        equity += value
        peak = max(peak, equity)
        max_dd = min(max_dd, equity - peak)
    return {
        "variant": variant, "trade_count": len(net),
        "ambiguous_count": ambiguous, "skipped_count": skipped,
        "win_rate_pct": round(100 * len(wins) / len(net), 2) if net else None,
        "expectancy_net_r": round(fmean(net), 5) if net else None,
        "profit_factor_net": round(sum(wins) / abs(sum(losses)), 4) if losses and sum(losses) else None,
        "total_net_r": round(sum(net), 4), "max_drawdown_r": round(max_dd, 4),
        "regime_breakdown": _regime_breakdown(trades),
        "trades": trades,
    }


def compare_ict_vwap_rsi(candles, *, warmup=60, horizon=32, fee_bps=5.0,
                          slippage_bps=2.0, funding_bps_per_8h=1.0,
                          funding_rate_by_timestamp=None, spread_snapshots=None,
                          max_spread_age_seconds=60, vwap_session_start_hour_utc=0):
    """Run matched A/B/C simulations over the same completed OHLCV series."""
    rows = list(candles)
    if len(rows) <= warmup + 1:
        raise ValueError("not enough candles for warmup and forward evaluation")
    if any(c.timestamp.tzinfo is None or c.timestamp.utcoffset() is None for c in rows):
        raise ValueError("timestamps must be timezone-aware")
    if rows != sorted(rows, key=lambda c: c.timestamp) or len({c.timestamp for c in rows}) != len(rows):
        raise ValueError("candles must be unique and chronologically ordered")
    if len({(c.symbol, c.timeframe, c.source) for c in rows}) != 1:
        raise ValueError("mixed symbol, timeframe or provider candles are prohibited")
    for value in (fee_bps, slippage_bps, funding_bps_per_8h):
        if not isfinite(float(value)) or value < 0:
            raise ValueError("cost assumptions must be finite and non-negative")
    funding_events = (_normalize_funding_events(funding_rate_by_timestamp)
                      if funding_rate_by_timestamp is not None else None)
    normalized_spreads = (_normalize_spread_snapshots(spread_snapshots)
                          if spread_snapshots is not None else None)
    if isinstance(max_spread_age_seconds, bool) or not isinstance(max_spread_age_seconds, (int, float)) or not isfinite(max_spread_age_seconds) or max_spread_age_seconds <= 0:
        raise ValueError("max_spread_age_seconds must be finite and positive")
    # Compute expensive ICT/VWAP/RSI evidence once per completed signal bar and
    # reuse it across all three matched execution variants.
    evidence_by_index = [None] * (len(rows) + 1)
    evidence_by_index_map = evaluate_ict_vwap_rsi_series(
        rows, start_index=warmup, vwap_session_start_hour_utc=vwap_session_start_hour_utc
    )
    for index, evidence in evidence_by_index_map.items():
        evidence_by_index[index] = evidence
    regime_cache = {}
    results = [_simulate_variant(rows, evidence_by_index, variant=v, warmup=warmup,
               horizon=horizon, fee_bps=fee_bps, slippage_bps=slippage_bps,
               funding_bps_per_8h=funding_bps_per_8h,
               funding_events=funding_events, spread_snapshots=normalized_spreads,
               max_spread_age_seconds=max_spread_age_seconds, regime_cache=regime_cache) for v in ("A", "B", "C")]
    return {
        "status": "RESEARCH_ONLY", "strategy": "ict_vwap_rsi_matched_ab_test",
        "vwap_anchor": f"UTC daily session starting {vwap_session_start_hour_utc:02d}:00" if vwap_session_start_hour_utc is not None else "cumulative supplied-window legacy",
        "symbol": rows[0].symbol, "timeframe": rows[0].timeframe,
        "source": rows[0].source, "candles": len(rows),
        "first_timestamp": rows[0].timestamp.isoformat(),
        "last_timestamp": rows[-1].timestamp.isoformat(),
        "execution": {"entry": "next completed candle open", "stop": "1x prior ATR(14)",
                      "target": "2R", "horizon_bars": horizon,
                      "fee_bps_per_side": fee_bps, "slippage_bps_per_side": slippage_bps,
                      "funding_model": "realized_exchange_settlements" if funding_events is not None else "estimated_bps_per_8h",
                      "estimated_funding_bps_per_8h": funding_bps_per_8h if funding_events is None else None,
                      "funding_sign_convention": "positive_rate_debits_longs_credits_shorts",
                      "funding_events_available": len(funding_events) if funding_events is not None else None,
                      "spread_model": "timestamped_order_book_half_spread" if normalized_spreads is not None else "unavailable_not_modeled",
                      "spread_snapshots_available": len(normalized_spreads) if normalized_spreads is not None else 0,
                      "max_spread_snapshot_age_seconds": max_spread_age_seconds if normalized_spreads is not None else None,
                      "ambiguous_same_bar": "excluded", "signal_uses_future_bars": False},
        "variants": {
            "A": {"name": "ICT baseline", "rules": "sweep + MSS + FVG", **results[0]},
            "B": {"name": "ICT + VWAP", "rules": "A + close on correct side of UTC session VWAP", **results[1]},
            "C": {"name": "ICT + VWAP + RSI", "rules": "B + RSI 50-70 long / 30-50 short", **results[2]},
        },
        "warning": ("Research-only simulator. VWAP resets at the configured UTC daily session boundary; "
                    + ("funding uses realized exchange settlement records; " if funding_events is not None else "funding is estimated per 8h; ")
                    + ("spread uses timestamped order-book snapshots; " if normalized_spreads is not None else "historical spread is unavailable and not modeled; ")
                    + "ATR brackets remain approximations. No edge or production readiness implied."),
    }



def validate_ict_vwap_rsi_oos(candles, *, train_bars=1000, test_bars=500,
                               step_bars=500, horizon=32, fee_bps=5.0,
                               slippage_bps=2.0, funding_bps_per_8h=1.0,
                               bootstrap_runs=2000, bootstrap_block_size=5,
                               funding_rate_by_timestamp=None, spread_snapshots=None,
                               max_spread_age_seconds=60):
    """Non-overlapping walk-forward A/B/C validation; each fold trades only OOS bars."""
    from atlas.research.oos_validation import _bootstrap_mean_ci
    rows = list(candles)
    if train_bars < 60 or test_bars < 20 or step_bars < test_bars:
        raise ValueError("train_bars>=60, test_bars>=20 and step_bars>=test_bars are required")
    if len(rows) < train_bars + test_bars:
        raise ValueError("insufficient candles for one ICT OOS fold")
    fold_results = []
    collected = {key: [] for key in "ABC"}
    start = train_bars
    while start + test_bars <= len(rows):
        train = rows[start - train_bars:start]
        test = rows[start:start + test_bars]
        combined = train + test
        result = compare_ict_vwap_rsi(combined, warmup=len(train), horizon=horizon,
            fee_bps=fee_bps, slippage_bps=slippage_bps,
            funding_bps_per_8h=funding_bps_per_8h,
            funding_rate_by_timestamp=funding_rate_by_timestamp,
            spread_snapshots=spread_snapshots,
            max_spread_age_seconds=max_spread_age_seconds)
        fold = {"train_start": train[0].timestamp.isoformat(),
                "train_end": train[-1].timestamp.isoformat(),
                "test_start": test[0].timestamp.isoformat(),
                "test_end": test[-1].timestamp.isoformat(), "variants": {}}
        for key in "ABC":
            trades = [t for t in result["variants"][key]["trades"]
                      if t["entry_index"] >= len(train) and t["exit_index"] < len(combined)]
            collected[key].extend(trades)
            net = [float(t["net_r"]) for t in trades]
            wins = [x for x in net if x > 0]
            losses = [x for x in net if x < 0]
            fold["variants"][key] = {
                "trades": len(net), "win_rate_pct": round(100 * len(wins) / len(net), 2) if net else None,
                "expectancy_net_r": round(fmean(net), 5) if net else None,
                "profit_factor_net": round(sum(wins) / abs(sum(losses)), 4) if losses else None,
                "total_net_r": round(sum(net), 4),
            }
        fold_results.append(fold)
        start += step_bars

    aggregate = {}
    for key in "ABC":
        trades = collected[key]
        net = [float(t["net_r"]) for t in trades]
        wins = [x for x in net if x > 0]
        losses = [x for x in net if x < 0]
        aggregate[key] = {
            "trade_count": len(net),
            "win_rate_pct": round(100 * len(wins) / len(net), 2) if net else None,
            "expectancy_net_r": round(fmean(net), 5) if net else None,
            "profit_factor_net": round(sum(wins) / abs(sum(losses)), 4) if losses else None,
            "total_net_r": round(sum(net), 4),
            "expectancy_ci_95_block": _bootstrap_mean_ci(net, runs=bootstrap_runs, block_size=bootstrap_block_size),
            "regime_breakdown": _regime_breakdown(trades),
            "trades": trades,
        }
    return {
        "status": "RESEARCH_ONLY", "strategy": "ict_vwap_rsi_walk_forward_oos",
        "symbol": rows[0].symbol, "timeframe": rows[0].timeframe,
        "source": rows[0].source, "candles": len(rows),
        "validation": {"train_bars": train_bars, "test_bars": test_bars,
                       "step_bars": step_bars, "fold_count": len(fold_results),
                       "non_overlapping_oos": True, "signal_uses_future_bars": False},
        "execution": {"entry": "next-bar open", "stop": "1x prior ATR(14)",
                      "target": "2R", "horizon_bars": horizon,
                      "fee_bps_per_side": fee_bps, "slippage_bps_per_side": slippage_bps,
                      "funding_model": "realized_exchange_settlements" if funding_rate_by_timestamp is not None else "estimated_bps_per_8h",
                      "estimated_funding_bps_per_8h": funding_bps_per_8h if funding_rate_by_timestamp is None else None,
                      "funding_sign_convention": "positive_rate_debits_longs_credits_shorts",
                      "funding_events_available": len(funding_rate_by_timestamp) if funding_rate_by_timestamp is not None else None,
                      "spread_model": "timestamped_order_book_half_spread" if spread_snapshots is not None else "unavailable_not_modeled",
                      "spread_snapshots_available": len(spread_snapshots) if spread_snapshots is not None else 0,
                      "max_spread_snapshot_age_seconds": max_spread_age_seconds if spread_snapshots is not None else None,
                      "ambiguous_same_bar": "excluded"},
        "vwap_anchor": "UTC daily session starting 00:00",
        "aggregate": aggregate, "folds": fold_results,
        "warning": "Research-only; UTC daily session VWAP, ATR brackets and funding assumptions remain model choices. Historical spread is unavailable and not modeled. OOS folds reduce leakage but do not establish production edge.",
    }
