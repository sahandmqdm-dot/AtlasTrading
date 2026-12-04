"""Experimental ICT + VWAP + RSI confluence detector.

Research only: returns descriptive evidence, never a TradeSignal or order command.
The caller must supply completed, single-source candles in chronological order.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, timedelta
from math import isfinite



@dataclass(frozen=True, slots=True)
class ICTVWAPRSIResult:
    side: str
    eligible: bool
    sweep: str
    market_structure_shift: bool
    fair_value_gap: str
    vwap_position: str
    rsi: float | None
    vwap: float | None
    reasons: tuple[str, ...]
    status: str = "RESEARCH_ONLY"


def _rsi(values: list[float], period: int) -> float | None:
    if len(values) <= period:
        return None
    changes = [b - a for a, b in zip(values[:-1], values[1:], strict=True)]
    gains = [max(x, 0.0) for x in changes]
    losses = [max(-x, 0.0) for x in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for gain, loss in zip(gains[period:], losses[period:], strict=True):
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def evaluate_ict_vwap_rsi(
    candles,
    *,
    sweep_lookback: int = 20,
    sequence_bars: int = 6,
    rsi_period: int = 14,
    min_fvg_atr: float = 0.10,
    long_rsi_min: float = 50.0,
    long_rsi_max: float = 70.0,
    short_rsi_min: float = 30.0,
    short_rsi_max: float = 50.0,
    vwap_session_start_hour_utc: int | None = None,
) -> ICTVWAPRSIResult:
    """Evaluate the latest bar using prior-only sweep levels and latest-bar evidence."""
    if vwap_session_start_hour_utc is not None and (isinstance(vwap_session_start_hour_utc, bool) or not isinstance(vwap_session_start_hour_utc, int) or not 0 <= vwap_session_start_hour_utc <= 23):
        raise ValueError("vwap_session_start_hour_utc must be None or an integer from 0 to 23")
    if sweep_lookback < 5 or sequence_bars < 2 or rsi_period < 2:
        raise ValueError("lookback, sequence and RSI periods are too small")
    if not isfinite(min_fvg_atr) or min_fvg_atr < 0:
        raise ValueError("min_fvg_atr must be finite and non-negative")
    required = max(sweep_lookback + 3, rsi_period + 2, 30)
    if len(candles) < required:
        raise ValueError(f"at least {required} candles are required")
    ordered = list(candles)
    timestamps = [c.timestamp for c in ordered]
    if any(t.tzinfo is None or t.utcoffset() is None for t in timestamps):
        raise ValueError("candle timestamps must be timezone-aware")
    if timestamps != sorted(timestamps) or len(set(timestamps)) != len(timestamps):
        raise ValueError("candles must be unique and ordered oldest to newest")
    identity = {(c.symbol, c.timeframe, c.source) for c in ordered}
    if len(identity) != 1:
        raise ValueError("mixed symbol, timeframe or provider candles are prohibited")
    for c in ordered:
        vals = [float(v) for v in (c.open, c.high, c.low, c.close, c.volume)]
        if not all(isfinite(v) for v in vals) or min(vals[:4]) <= 0 or vals[4] < 0:
            raise ValueError("invalid OHLCV values")
        if c.high < max(c.open, c.close, c.low) or c.low > min(c.open, c.close, c.high):
            raise ValueError("invalid OHLC bounds")

    highs = [float(c.high) for c in ordered]
    lows = [float(c.low) for c in ordered]
    closes = [float(c.close) for c in ordered]
    opens = [float(c.open) for c in ordered]
    volumes = [float(c.volume) for c in ordered]
    n = len(ordered)
    last = n - 1

    # Sweep candidates are strictly before the latest bar. Reference liquidity
    # levels are calculated only from candles preceding each candidate.
    sweep_side = "NONE"
    sweep_index = None
    first = max(sweep_lookback, n - sequence_bars - 1)
    for i in range(first, n - 2):
        prior_high = max(highs[i - sweep_lookback:i])
        prior_low = min(lows[i - sweep_lookback:i])
        if highs[i] > prior_high and closes[i] < prior_high:
            sweep_side, sweep_index = "BUY_SIDE", i
        elif lows[i] < prior_low and closes[i] > prior_low:
            sweep_side, sweep_index = "SELL_SIDE", i

    bullish_mss = bearish_mss = False
    if sweep_index is not None and sweep_index < last:
        post_highs = highs[sweep_index + 1:last]
        post_lows = lows[sweep_index + 1:last]
        if post_highs and post_lows:
            bullish_mss = closes[last] > max(post_highs)
            bearish_mss = closes[last] < min(post_lows)

    # Three-candle ICT imbalance. A gap must be meaningful relative to ATR.
    true_ranges = []
    for i in range(1, n):
        true_ranges.append(max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        ))
    atr = sum(true_ranges[-14:]) / min(14, len(true_ranges))
    fvg = "NONE"
    fvg_size = 0.0
    if lows[last] > highs[last - 2]:
        fvg_size = lows[last] - highs[last - 2]
        if atr > 0 and fvg_size / atr >= min_fvg_atr:
            fvg = "BULLISH"
    elif highs[last] < lows[last - 2]:
        fvg_size = lows[last - 2] - highs[last]
        if atr > 0 and fvg_size / atr >= min_fvg_atr:
            fvg = "BEARISH"

    # The detector needs only the latest cumulative/session VWAP value. Compute it
    # directly instead of constructing a full pandas frame on every historical
    # bar; this is algebraically identical to calculate_vwap(mode="cumulative").
    if vwap_session_start_hour_utc is None:
        session_start = 0
    else:
        latest_utc = ordered[-1].timestamp.astimezone(UTC)
        session_start = int(vwap_session_start_hour_utc)
        session_key = (latest_utc - timedelta(hours=session_start)).date()
    selected = [i for i, candle in enumerate(ordered) if vwap_session_start_hour_utc is None or (candle.timestamp.astimezone(UTC) - timedelta(hours=session_start)).date() == session_key]
    total_volume = sum(volumes[i] for i in selected)
    vwap_value = (
        sum(((highs[i] + lows[i] + closes[i]) / 3.0) * volumes[i] for i in selected) / total_volume
        if total_volume > 0 else None
    )
    rsi_value = _rsi(closes, rsi_period)
    vwap_position = (
        "ABOVE" if vwap_value is not None and closes[-1] > vwap_value
        else "BELOW" if vwap_value is not None and closes[-1] < vwap_value
        else "UNAVAILABLE"
    )

    long_ok = (
        sweep_side == "SELL_SIDE" and bullish_mss and fvg == "BULLISH"
        and vwap_position == "ABOVE" and rsi_value is not None
        and long_rsi_min <= rsi_value <= long_rsi_max
    )
    short_ok = (
        sweep_side == "BUY_SIDE" and bearish_mss and fvg == "BEARISH"
        and vwap_position == "BELOW" and rsi_value is not None
        and short_rsi_min <= rsi_value <= short_rsi_max
    )
    side = "LONG" if long_ok else "SHORT" if short_ok else "HOLD"
    reasons = []
    if sweep_side == "NONE": reasons.append("no confirmed recent liquidity sweep")
    if not (bullish_mss or bearish_mss): reasons.append("no post-sweep market structure shift")
    if fvg == "NONE": reasons.append("no qualifying three-candle fair value gap")
    if vwap_position == "UNAVAILABLE": reasons.append("VWAP unavailable")
    if rsi_value is None: reasons.append("RSI unavailable")
    if side == "HOLD": reasons.append("full ICT+VWAP+RSI conjunction not satisfied")
    return ICTVWAPRSIResult(
        side=side, eligible=side != "HOLD", sweep=sweep_side,
        market_structure_shift=bullish_mss or bearish_mss,
        fair_value_gap=fvg, vwap_position=vwap_position, rsi=rsi_value,
        vwap=vwap_value, reasons=tuple(reasons),
    )


def evaluate_ict_vwap_rsi_series(candles, *, start_index: int = 60,
                                  sweep_lookback: int = 20, sequence_bars: int = 6,
                                  rsi_period: int = 14, min_fvg_atr: float = 0.10,
                                  long_rsi_min: float = 50.0, long_rsi_max: float = 70.0,
                                  short_rsi_min: float = 30.0, short_rsi_max: float = 50.0,
                                  vwap_session_start_hour_utc: int | None = None):
    """Compute latest-bar evidence for every prefix in one streaming pass.

    Returned mapping is keyed by the next-open entry index: key ``i`` contains
    the detector result built exclusively from candles ``[:i]``. This avoids
    repeatedly rebuilding pandas frames and rescanning all history per bar.
    """
    if vwap_session_start_hour_utc is not None and (isinstance(vwap_session_start_hour_utc, bool) or not isinstance(vwap_session_start_hour_utc, int) or not 0 <= vwap_session_start_hour_utc <= 23):
        raise ValueError("vwap_session_start_hour_utc must be None or an integer from 0 to 23")
    ordered = list(candles)
    if start_index < 30 or sweep_lookback < 5 or sequence_bars < 2 or rsi_period < 2:
        raise ValueError("invalid streaming detector parameters")
    if len(ordered) <= start_index:
        raise ValueError("not enough candles for requested start_index")
    timestamps = [c.timestamp for c in ordered]
    if any(t.tzinfo is None or t.utcoffset() is None for t in timestamps):
        raise ValueError("candle timestamps must be timezone-aware")
    if timestamps != sorted(timestamps) or len(set(timestamps)) != len(timestamps):
        raise ValueError("candles must be unique and ordered oldest to newest")
    if len({(c.symbol, c.timeframe, c.source) for c in ordered}) != 1:
        raise ValueError("mixed symbol, timeframe or provider candles are prohibited")
    opens, highs, lows, closes, volumes = [], [], [], [], []
    for c in ordered:
        o, h, l, cl, v = map(float, (c.open, c.high, c.low, c.close, c.volume))
        if not all(isfinite(x) for x in (o, h, l, cl, v)) or min(o, h, l, cl) <= 0 or v < 0:
            raise ValueError("invalid OHLCV values")
        if h < max(o, cl, l) or l > min(o, cl, h):
            raise ValueError("invalid OHLC bounds")
        opens.append(o); highs.append(h); lows.append(l); closes.append(cl); volumes.append(v)

    true_ranges = [0.0] * len(ordered)
    cumulative_pv = cumulative_volume = 0.0
    active_session_key = None
    rsi_changes = []
    avg_gain = avg_loss = None
    output = {}
    for idx in range(len(ordered)):
        typical = (highs[idx] + lows[idx] + closes[idx]) / 3.0
        if vwap_session_start_hour_utc is not None:
            session_key = (ordered[idx].timestamp.astimezone(UTC) - timedelta(hours=vwap_session_start_hour_utc)).date()
            if session_key != active_session_key:
                cumulative_pv = cumulative_volume = 0.0
                active_session_key = session_key
        cumulative_pv += typical * volumes[idx]
        cumulative_volume += volumes[idx]
        if idx:
            change = closes[idx] - closes[idx - 1]
            gain, loss = max(change, 0.0), max(-change, 0.0)
            rsi_changes.append((gain, loss))
            count = len(rsi_changes)
            if count <= rsi_period:
                if count == rsi_period:
                    avg_gain = sum(x[0] for x in rsi_changes) / rsi_period
                    avg_loss = sum(x[1] for x in rsi_changes) / rsi_period
            else:
                avg_gain = (avg_gain * (rsi_period - 1) + gain) / rsi_period
                avg_loss = (avg_loss * (rsi_period - 1) + loss) / rsi_period
            true_ranges[idx] = max(highs[idx] - lows[idx], abs(highs[idx] - closes[idx - 1]), abs(lows[idx] - closes[idx - 1]))

        n = idx + 1
        if n < start_index:
            continue
        last = idx
        sweep_side, sweep_index = "NONE", None
        first = max(sweep_lookback, n - sequence_bars - 1)
        for candidate in range(first, n - 2):
            prior_high = max(highs[candidate - sweep_lookback:candidate])
            prior_low = min(lows[candidate - sweep_lookback:candidate])
            if highs[candidate] > prior_high and closes[candidate] < prior_high:
                sweep_side, sweep_index = "BUY_SIDE", candidate
            elif lows[candidate] < prior_low and closes[candidate] > prior_low:
                sweep_side, sweep_index = "SELL_SIDE", candidate
        bullish_mss = bearish_mss = False
        if sweep_index is not None:
            post_highs = highs[sweep_index + 1:last]
            post_lows = lows[sweep_index + 1:last]
            if post_highs and post_lows:
                bullish_mss = closes[last] > max(post_highs)
                bearish_mss = closes[last] < min(post_lows)
        atr_values = true_ranges[max(1, n - 14):n]
        atr = sum(atr_values) / min(14, len(atr_values)) if atr_values else 0.0
        fvg, fvg_size = "NONE", 0.0
        if lows[last] > highs[last - 2]:
            fvg_size = lows[last] - highs[last - 2]
            if atr > 0 and fvg_size / atr >= min_fvg_atr: fvg = "BULLISH"
        elif highs[last] < lows[last - 2]:
            fvg_size = lows[last - 2] - highs[last]
            if atr > 0 and fvg_size / atr >= min_fvg_atr: fvg = "BEARISH"
        rsi_value = None
        if len(rsi_changes) > rsi_period and avg_gain is not None and avg_loss is not None:
            rsi_value = 100.0 if avg_loss == 0 and avg_gain > 0 else 50.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
        vwap_value = cumulative_pv / cumulative_volume if cumulative_volume > 0 else None
        vwap_position = "ABOVE" if vwap_value is not None and closes[last] > vwap_value else "BELOW" if vwap_value is not None and closes[last] < vwap_value else "UNAVAILABLE"
        long_ok = sweep_side == "SELL_SIDE" and bullish_mss and fvg == "BULLISH" and vwap_position == "ABOVE" and rsi_value is not None and long_rsi_min <= rsi_value <= long_rsi_max
        short_ok = sweep_side == "BUY_SIDE" and bearish_mss and fvg == "BEARISH" and vwap_position == "BELOW" and rsi_value is not None and short_rsi_min <= rsi_value <= short_rsi_max
        side = "LONG" if long_ok else "SHORT" if short_ok else "HOLD"
        reasons = []
        if sweep_side == "NONE": reasons.append("no confirmed recent liquidity sweep")
        if not (bullish_mss or bearish_mss): reasons.append("no post-sweep market structure shift")
        if fvg == "NONE": reasons.append("no qualifying three-candle fair value gap")
        if vwap_position == "UNAVAILABLE": reasons.append("VWAP unavailable")
        if rsi_value is None: reasons.append("RSI unavailable")
        if side == "HOLD": reasons.append("full ICT+VWAP+RSI conjunction not satisfied")
        output[n] = ICTVWAPRSIResult(side, side != "HOLD", sweep_side,
            bullish_mss or bearish_mss, fvg, vwap_position, rsi_value,
            vwap_value, tuple(reasons))
    return output
