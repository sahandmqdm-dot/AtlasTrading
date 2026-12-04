"""Point-in-time, single-venue OHLCV feature builder (research-only)."""
from __future__ import annotations

from datetime import datetime, timedelta
from math import isfinite
from typing import Iterable

import pandas as pd

from atlas.market_data.base import OHLCV
from atlas.research.dataset_snapshot import build_dataset_snapshot
from atlas.analysis.indicators import analyze_indicators
from atlas.trading.backtest import _timeframe_seconds


FEATURE_VERSION = "ohlcv-trend-features-v1"


class PointInTimeFeatureError(ValueError):
    """Input candles cannot safely support a point-in-time feature snapshot."""


def _require_aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise PointInTimeFeatureError(f"{field} must be a timezone-aware datetime")
    return value


def build_point_in_time_trend_features(
    candles: Iterable[OHLCV], *, as_of: datetime, expected_source: str,
    max_data_age_seconds: int | None = None,
) -> dict:
    """Build causal trend features from one venue and only fully closed candles.

    OHLCV.timestamp is treated as candle OPEN time, matching Atlas provider/store
    contracts. By default, the last close may be at most two candle intervals old.
    Historical replay can set as_of to the historical decision timestamp; this
    never relaxes the closed-candle or source-isolation checks.
    """
    as_of = _require_aware(as_of, "as_of")
    if not isinstance(expected_source, str) or not expected_source.strip():
        raise PointInTimeFeatureError("expected_source is required; venue fallback is forbidden")
    rows = list(candles)
    if len(rows) < 60:
        raise PointInTimeFeatureError("at least 60 candles are required")
    source = expected_source.strip().lower()
    if any(not isinstance(row, OHLCV) for row in rows):
        raise PointInTimeFeatureError("all rows must be OHLCV records")
    if any(not isinstance(row.source, str) or row.source.strip().lower() != source for row in rows):
        raise PointInTimeFeatureError("mixed or unexpected venue source; no cross-venue substitution")
    try:
        manifest = build_dataset_snapshot(rows)
        interval = _timeframe_seconds(manifest["timeframe"])
    except (TypeError, ValueError, AttributeError) as exc:
        raise PointInTimeFeatureError(f"dataset validation failed: {exc}") from exc
    if manifest["gap_count"]:
        raise PointInTimeFeatureError(f"dataset contains {manifest['gap_count']} missing candle(s)")

    ordered = sorted(rows, key=lambda row: row.timestamp)
    open_times = [row.timestamp for row in ordered]
    if len(set(open_times)) != len(open_times):
        raise PointInTimeFeatureError("duplicate candle timestamps are not permitted")
    last_close_time = ordered[-1].timestamp + timedelta(seconds=interval)
    if last_close_time > as_of:
        raise PointInTimeFeatureError("latest candle is not closed as of decision time")
    max_age = interval * 2 if max_data_age_seconds is None else max_data_age_seconds
    if isinstance(max_age, bool) or not isinstance(max_age, int) or max_age < 0:
        raise PointInTimeFeatureError("max_data_age_seconds must be a non-negative integer")
    data_age = (as_of - last_close_time).total_seconds()
    if data_age > max_age:
        raise PointInTimeFeatureError(
            f"latest closed candle is stale ({int(data_age)}s old; limit {max_age}s)"
        )

    frame = pd.DataFrame({
        "open": [float(row.open) for row in ordered],
        "high": [float(row.high) for row in ordered],
        "low": [float(row.low) for row in ordered],
        "close": [float(row.close) for row in ordered],
        "volume": [float(row.volume) for row in ordered],
    })
    if not all(isfinite(float(value)) for value in frame.to_numpy().ravel()):
        raise PointInTimeFeatureError("OHLCV contains non-finite numeric values")

    close = frame["close"]
    ema_fast = float(close.ewm(span=9, adjust=False).mean().iloc[-1])
    ema_slow = float(close.ewm(span=21, adjust=False).mean().iloc[-1])
    price = float(close.iloc[-1])
    momentum_5 = (price / float(close.iloc[-6]) - 1.0) * 100.0
    momentum_20 = (price / float(close.iloc[-21]) - 1.0) * 100.0
    indicators = analyze_indicators(frame)
    trend_strength = min(1.0, max(0.0, indicators.adx_14 / 50.0))
    if indicators.adx_14 >= 25:
        regime = "strong_trend"
    elif indicators.adx_14 >= 18:
        regime = "weak_trend"
    else:
        regime = "range"
    volume_mean = float(frame["volume"].iloc[-21:-1].mean())
    volume_ratio = float(frame["volume"].iloc[-1] / volume_mean) if volume_mean > 0 else 0.0
    prior_high = float(frame["high"].iloc[-21:-1].max())
    prior_low = float(frame["low"].iloc[-21:-1].min())

    return {
        "as_of": as_of.isoformat(),
        "data_timestamp": last_close_time.isoformat(),
        "dataset_fingerprint": manifest["dataset_hash"],
        "feature_version": FEATURE_VERSION,
        "symbol": manifest["symbol"],
        "timeframe": manifest["timeframe"],
        "source": source,
        "price": price,
        "ema_fast": ema_fast,
        "ema_slow": ema_slow,
        "momentum_5_pct": momentum_5,
        "momentum_20_pct": momentum_20,
        "trend_strength": trend_strength,
        "regime_detail": regime,
        "rsi": indicators.rsi_14,
        "macd_histogram": indicators.macd_histogram,
        "volume_ratio": volume_ratio,
        "volume_confirmation": volume_ratio >= 1.2,
        "breakout_up": price > prior_high,
        "breakout_down": price < prior_low,
        "atr_pct": indicators.atr_pct,
        "adx_14": indicators.adx_14,
        "closed_candle_count": len(ordered),
        "gap_count": manifest["gap_count"],
        "data_age_seconds": data_age,
        "max_data_age_seconds": max_age,
    }
