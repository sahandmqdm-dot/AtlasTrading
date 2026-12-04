"""Deterministic RSI/momentum analysis; no signal execution or future candle access."""
from __future__ import annotations
from dataclasses import dataclass, asdict
from math import isfinite
from typing import Any
import pandas as pd


@dataclass(frozen=True, slots=True)
class MomentumSnapshot:
    rsi_7: float | None
    rsi_14: float | None
    rsi_21: float | None
    rsi_14_slope: float | None
    regime: str
    state: str
    notes: tuple[str, ...]
    advisory_only: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _rsi_wilder(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.where(avg_loss != 0)
    rsi = 100 - (100 / (1 + rs))
    rsi = rsi.mask((avg_loss == 0) & (avg_gain > 0), 100.0)
    rsi = rsi.mask((avg_gain == 0) & (avg_loss > 0), 0.0)
    rsi = rsi.mask((avg_gain == 0) & (avg_loss == 0), 50.0)
    return rsi


def analyze_momentum(candles: pd.DataFrame, *, periods: tuple[int, ...] = (7, 14, 21), slope_lookback: int = 3) -> MomentumSnapshot:
    """Analyze supplied closed candles only. Caller must exclude forming candles."""
    if not isinstance(candles, pd.DataFrame) or 'close' not in candles.columns:
        raise ValueError("candles must be a DataFrame containing close")
    if len(periods) != 3 or any(isinstance(p, bool) or not isinstance(p, int) or p < 2 for p in periods):
        raise ValueError("periods must contain three integers >= 2")
    if slope_lookback < 1:
        raise ValueError("slope_lookback must be positive")
    close = pd.to_numeric(candles['close'], errors='coerce').dropna().astype(float)
    if len(close) != len(candles) or len(close) < max(periods) + slope_lookback + 1:
        raise ValueError("insufficient or invalid close data")
    if not all(isfinite(x) and x > 0 for x in close):
        raise ValueError("close values must be finite and positive")
    series = {p: _rsi_wilder(close, p) for p in periods}
    vals = {p: float(series[p].iloc[-1]) for p in periods}
    core = series[14] if 14 in series else series[periods[1]]
    core_period = 14 if 14 in series else periods[1]
    slope = float(core.iloc[-1] - core.iloc[-1-slope_lookback])
    r14 = vals.get(14, vals[periods[1]])
    if r14 >= 60 and slope >= 0:
        regime = 'BULL_MOMENTUM'
    elif r14 <= 40 and slope <= 0:
        regime = 'BEAR_MOMENTUM'
    elif 45 <= r14 <= 55 and abs(slope) < 3:
        regime = 'NEUTRAL'
    else:
        regime = 'TRANSITION'
    state = 'OVERBOUGHT' if r14 >= 70 else 'OVERSOLD' if r14 <= 30 else 'MID_RANGE'
    notes = [f'RSI {p}: {v:.2f}' for p, v in vals.items()]
    notes.append(f'RSI{core_period} change over {slope_lookback} bars: {slope:+.2f}')
    notes.append('RSI levels are contextual; do not use alone to open a trade.')
    return MomentumSnapshot(vals[periods[0]], vals[periods[1]], vals[periods[2]], slope, regime, state, tuple(notes))
