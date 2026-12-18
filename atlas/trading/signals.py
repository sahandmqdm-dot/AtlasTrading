from math import isfinite
from statistics import fmean

from atlas.market_data.base import OHLCV
from atlas.trading.models import Direction, RiskParameters, TradeSignal
from atlas.trading.risk import build_bracket, risk_gate


def _ema(xs, period):
    a = 2 / (period + 1)
    value = xs[0]
    for x in xs[1:]:
        value = a * x + (1 - a) * value
    return value


def _atr(rows, period=14):
    ranges = []
    for i in range(1, len(rows)):
        c, p = rows[i], rows[i - 1]
        ranges.append(
            max(float(c.high - c.low), abs(float(c.high - p.close)), abs(float(c.low - p.close)))
        )
    if not ranges:
        raise ValueError("Insufficient candles for ATR")
    return fmean(ranges[-period:])


def _directional_scores(rows):
    """Transparent trend/momentum/structure score; heuristic, not calibrated probability."""
    closes = [float(c.close) for c in rows]
    highs = [float(c.high) for c in rows]
    lows = [float(c.low) for c in rows]
    price = closes[-1]
    fast = _ema(closes[-50:], 9)
    slow = _ema(closes[-50:], 21)
    momentum4 = (price / closes[-5] - 1) * 100
    momentum12 = (price / closes[-13] - 1) * 100
    # Each feature is capped to prevent a single extreme candle dominating.
    scores = {"LONG": 0.0, "SHORT": 0.0}
    reasons = {"LONG": [], "SHORT": []}

    def add(side, weight, reason):
        scores[side] += weight
        reasons[side].append(reason)

    if fast > slow:
        add("LONG", 1.0, "EMA9 above EMA21")
    elif fast < slow:
        add("SHORT", 1.0, "EMA9 below EMA21")
    if price > fast:
        add("LONG", 0.5, "price above EMA9")
    elif price < fast:
        add("SHORT", 0.5, "price below EMA9")
    if momentum4 > 0.05:
        add(
            "LONG",
            min(1.0, 0.5 + min(momentum4, 2.0) * 0.25),
            f"4-candle momentum +{momentum4:.3f}%",
        )
    elif momentum4 < -0.05:
        add(
            "SHORT",
            min(1.0, 0.5 + min(abs(momentum4), 2.0) * 0.25),
            f"4-candle momentum {momentum4:.3f}%",
        )
    if momentum12 > 0.10:
        add("LONG", 0.75, f"12-candle momentum +{momentum12:.3f}%")
    elif momentum12 < -0.10:
        add("SHORT", 0.75, f"12-candle momentum {momentum12:.3f}%")
    rsi_changes = [b - a for a, b in zip(closes[-15:-1], closes[-14:], strict=False)]
    gains = [max(x, 0.0) for x in rsi_changes]
    losses = [max(-x, 0.0) for x in rsi_changes]
    ag, al = fmean(gains) if gains else 0.0, fmean(losses) if losses else 0.0
    rsi = 100.0 if al == 0 and ag > 0 else (50.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al))
    if 52 <= rsi <= 70:
        add("LONG", 0.5, f"RSI supportive ({rsi:.1f})")
    elif 30 <= rsi <= 48:
        add("SHORT", 0.5, f"RSI supportive ({rsi:.1f})")
    prior_high, prior_low = max(highs[-21:-1]), min(lows[-21:-1])
    if price > prior_high:
        add("LONG", 1.0, "20-candle high breakout")
    elif price < prior_low:
        add("SHORT", 1.0, "20-candle low breakdown")
    avg_volume = fmean([float(c.volume) for c in rows[-21:-1]])
    vol_ratio = float(rows[-1].volume) / avg_volume if avg_volume > 0 else 0.0
    if vol_ratio >= 1.5:
        if price > float(rows[-1].open):
            add("LONG", 0.5, f"volume expansion {vol_ratio:.2f}x with bullish candle")
        elif price < float(rows[-1].open):
            add("SHORT", 0.5, f"volume expansion {vol_ratio:.2f}x with bearish candle")
    return scores, reasons, rsi, momentum4, momentum12


def generate_signal(
    candles: list[OHLCV], *, data_valid=True, parameters: RiskParameters | None = None
):
    params = parameters or RiskParameters()
    params.validate()
    if len(candles) < 30:
        raise ValueError("At least 30 confirmed candles required")
    rows = sorted(candles, key=lambda c: c.timestamp)
    closes = [float(c.close) for c in rows]
    last = rows[-1]
    if any(not isfinite(x) or x <= 0 for x in closes):
        raise ValueError("Invalid close price")
    if any(not isfinite(float(c.volume)) or float(c.volume) < 0 for c in rows):
        raise ValueError("Invalid candle volume")
    atr = _atr(rows)
    atr_pct = atr / closes[-1] * 100
    valid, gate_reason = risk_gate(atr_pct=atr_pct, data_valid=data_valid, parameters=params)
    scores, reasons_by_side, rsi, momentum4, momentum12 = _directional_scores(rows)
    threshold = 2.25
    direction = None
    confidence = 0.0
    reasons = [
        gate_reason,
        f"score LONG={scores['LONG']:.2f}, SHORT={scores['SHORT']:.2f}; threshold={threshold:.2f}",
        f"RSI={rsi:.1f}, momentum4={momentum4:.3f}%, momentum12={momentum12:.3f}%",
    ]
    if valid:
        long_score, short_score = scores["LONG"], scores["SHORT"]
        if long_score >= threshold and long_score - short_score >= 0.75:
            direction = Direction.LONG
            confidence = min(0.85, 0.50 + (long_score - threshold) * 0.10)
            reasons.extend(reasons_by_side["LONG"])
        elif short_score >= threshold and short_score - long_score >= 0.75:
            direction = Direction.SHORT
            confidence = min(0.85, 0.50 + (short_score - threshold) * 0.10)
            reasons.extend(reasons_by_side["SHORT"])
        else:
            reasons.append("directional score or separation below entry threshold")
    stop, target = build_bracket(direction, closes[-1], atr, params) if direction else (None, None)
    return TradeSignal(
        last.symbol,
        last.timeframe,
        last.timestamp,
        direction,
        confidence,
        closes[-1],
        stop,
        target,
        tuple(reasons),
        data_valid,
    )
