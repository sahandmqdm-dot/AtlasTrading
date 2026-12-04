"""Volume-weighted average price tools; deterministic and research-only.

Input candles must belong to one symbol, timeframe and provider. Session boundaries
are explicit: the module never guesses exchange sessions or silently resets at UTC.
"""
from __future__ import annotations

from datetime import datetime
from math import isfinite

import pandas as pd


def _validated(candles: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    required = {"high", "low", "close", "volume"}
    if not isinstance(candles, pd.DataFrame) or not required.issubset(candles.columns):
        raise ValueError(f"candles must contain {sorted(required)}")
    x = candles.copy()
    numeric = x[["high", "low", "close", "volume"]].apply(pd.to_numeric, errors="coerce")
    if numeric.empty or numeric.isna().any().any():
        raise ValueError("OHLCV values must be finite numeric values")
    if not all(isfinite(float(v)) for v in numeric.to_numpy().ravel()):
        raise ValueError("OHLCV values must be finite numeric values")
    if (numeric[["high", "low", "close"]] <= 0).any().any() or (numeric.volume < 0).any():
        raise ValueError("prices must be positive and volume non-negative")
    if (numeric.high < numeric.low).any() or (numeric.high < numeric.close).any() or (
        numeric.low > numeric.close
    ).any():
        raise ValueError("invalid OHLC relationships")
    if "open" in x:
        op = pd.to_numeric(x["open"], errors="coerce")
        if op.isna().any() or (op <= 0).any() or (numeric.high < op).any() or (numeric.low > op).any():
            raise ValueError("invalid open price")
    typical = (numeric.high + numeric.low + numeric.close) / 3.0
    return numeric, typical


def _timestamps(frame: pd.DataFrame) -> pd.Series:
    if "timestamp" in frame:
        values = pd.to_datetime(frame["timestamp"], errors="coerce", utc=True)
    elif isinstance(frame.index, pd.DatetimeIndex):
        values = pd.Series(pd.to_datetime(frame.index, utc=True), index=frame.index)
    else:
        raise ValueError("timestamp column or DatetimeIndex is required for time anchoring")
    if values.isna().any() or not values.is_monotonic_increasing or values.duplicated().any():
        raise ValueError("timestamps must be valid, unique and ordered oldest to newest")
    return pd.Series(values.to_numpy(), index=frame.index)


def calculate_vwap(
    candles: pd.DataFrame,
    *,
    mode: str = "cumulative",
    start_time: datetime | pd.Timestamp | None = None,
    window: int | None = None,
    session_start_hour_utc: int = 0,
    band_multipliers: tuple[float, ...] = (1.0, 2.0),
) -> pd.DataFrame:
    """Return VWAP and volume-weighted deviation bands.

    Modes: cumulative (from first supplied candle), session (UTC daily reset at
    session_start_hour_utc), anchored (explicit timezone-aware start_time), or
    rolling (fixed number of candles).
    Weighted standard deviation is population-weighted, not sample deviation.
    """
    x, typical = _validated(candles)
    if mode not in {"cumulative", "session", "anchored", "rolling"}:
        raise ValueError("mode must be cumulative, session, anchored or rolling")
    if mode == "anchored" and start_time is None:
        raise ValueError("anchored mode requires an explicit timezone-aware start_time")
    if mode != "anchored" and start_time is not None:
        raise ValueError("start_time is only valid for anchored mode")
    if isinstance(session_start_hour_utc, bool) or not isinstance(session_start_hour_utc, int) or not 0 <= session_start_hour_utc <= 23:
        raise ValueError("session_start_hour_utc must be an integer from 0 to 23")
    if mode == "rolling" and (window is None or not isinstance(window, int) or window <= 0):
        raise ValueError("rolling mode requires a positive integer window")
    if mode != "rolling" and window is not None:
        raise ValueError("window is only valid for rolling mode")
    if not band_multipliers or any(not isfinite(float(m)) or float(m) <= 0 for m in band_multipliers):
        raise ValueError("band multipliers must be finite and positive")

    volume = x.volume.astype(float)
    pv = typical.astype(float) * volume
    if mode in {"session", "anchored"}:
        ts = _timestamps(candles)
        if mode == "anchored":
            anchor = pd.Timestamp(start_time)
            if anchor.tzinfo is None:
                raise ValueError("start_time must be timezone-aware")
            anchor = anchor.tz_convert("UTC")
            active = ts >= anchor
            volume = volume.where(active, 0.0)
            pv = pv.where(active, 0.0)

    if mode == "session":
        ts = _timestamps(candles)
        shifted = ts - pd.Timedelta(hours=session_start_hour_utc)
        session_keys = shifted.dt.floor("D")
        sum_v = volume.groupby(session_keys, sort=False).cumsum()
        sum_pv = pv.groupby(session_keys, sort=False).cumsum()
        sum_p2v = (typical.astype(float).pow(2) * volume).groupby(session_keys, sort=False).cumsum()
    elif mode == "rolling":
        sum_v = volume.rolling(window, min_periods=1).sum()
        sum_pv = pv.rolling(window, min_periods=1).sum()
        sum_p2v = (typical.astype(float).pow(2) * volume).rolling(window, min_periods=1).sum()
    else:
        sum_v = volume.cumsum()
        sum_pv = pv.cumsum()
        sum_p2v = (typical.astype(float).pow(2) * volume).cumsum()

    vwap = sum_pv.div(sum_v.where(sum_v > 0))
    variance = (sum_p2v.div(sum_v.where(sum_v > 0)) - vwap.pow(2)).clip(lower=0)
    deviation = variance.pow(0.5)
    result = pd.DataFrame({"vwap": vwap, "stdev": deviation}, index=candles.index)
    for multiplier in band_multipliers:
        suffix = str(float(multiplier)).replace(".", "_").rstrip("0").rstrip("_")
        result[f"upper_{suffix}"] = vwap + float(multiplier) * deviation
        result[f"lower_{suffix}"] = vwap - float(multiplier) * deviation
    result["volume_sum"] = sum_v
    result["valid"] = sum_v > 0
    return result


def vwap_distance_pct(price: float, vwap: float) -> float:
    """Signed percentage distance from VWAP; positive means price above VWAP."""
    p, v = float(price), float(vwap)
    if not isfinite(p) or not isfinite(v) or p <= 0 or v <= 0:
        raise ValueError("price and vwap must be finite and positive")
    return (p / v - 1.0) * 100.0
