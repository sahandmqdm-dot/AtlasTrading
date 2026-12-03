"""Leakage-aware evaluation of forecasts against exact historical OHLCV bars.

OHLCV timestamps are interpreted as candle-open times. A target close is not
observable until one full timeframe interval after its candle-open timestamp.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import StrEnum

from atlas.analysis.forecast_ledger import (
    ForecastOutcome,
    ForecastRecord,
    label_forward_outcome,
)
from atlas.market_data.base import OHLCV


class EvaluationStatus(StrEnum):
    READY = "READY"
    PENDING = "PENDING"
    INVALID = "INVALID"


@dataclass(frozen=True, slots=True)
class ForecastEvaluation:
    prediction_id: str
    status: EvaluationStatus
    outcome: ForecastOutcome | None
    target_close_at: datetime | None
    reason: str


def _timeframe_interval(timeframe: str) -> timedelta:
    if len(timeframe) < 2 or not timeframe[:-1].isdigit():
        raise ValueError("unsupported timeframe")
    count = int(timeframe[:-1])
    unit = timeframe[-1].lower()
    seconds = {"m": 60, "h": 3600, "d": 86400, "w": 604800}.get(unit)
    if count <= 0 or seconds is None:
        raise ValueError("unsupported timeframe")
    return timedelta(seconds=count * seconds)


def evaluate_forecast(
    forecast: ForecastRecord,
    candles: list[OHLCV],
    *,
    as_of: datetime,
    neutral_band_bps: Decimal = Decimal("0"),
) -> ForecastEvaluation:
    """Evaluate only the exact contiguous target bar; never substitute nearby bars."""
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    if forecast.reference_candle_at is None:
        return ForecastEvaluation(
            forecast.prediction_id, EvaluationStatus.INVALID, None, None,
            "forecast has no reference candle timestamp",
        )
    try:
        interval = _timeframe_interval(forecast.timeframe)
    except ValueError as exc:
        return ForecastEvaluation(
            forecast.prediction_id, EvaluationStatus.INVALID, None, None, str(exc)
        )
    anchor_at = forecast.reference_candle_at.astimezone(timezone.utc)
    target_open_at = anchor_at + interval * forecast.horizon_bars
    target_close_at = target_open_at + interval
    if not candles:
        status = (
            EvaluationStatus.INVALID
            if as_of.astimezone(timezone.utc) >= target_close_at
            else EvaluationStatus.PENDING
        )
        reason = (
            "historical candles are unavailable after the declared horizon elapsed"
            if status == EvaluationStatus.INVALID
            else "target horizon candles have not arrived yet"
        )
        return ForecastEvaluation(
            forecast.prediction_id, status, None, target_close_at, reason,
        )

    normalized: list[tuple[datetime, OHLCV]] = []
    for index, candle in enumerate(candles):
        stamp = candle.timestamp
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            return ForecastEvaluation(
                forecast.prediction_id, EvaluationStatus.INVALID, None, None,
                f"candle {index} timestamp is not timezone-aware",
            )
        if (
            candle.symbol != forecast.symbol
            or candle.timeframe != forecast.timeframe
            or candle.source != forecast.source
        ):
            return ForecastEvaluation(
                forecast.prediction_id, EvaluationStatus.INVALID, None, None,
                "candle instrument, timeframe, or source does not match forecast",
            )
        normalized.append((stamp.astimezone(timezone.utc), candle))

    stamps = [item[0] for item in normalized]
    if any(right <= left for left, right in zip(stamps, stamps[1:])):
        return ForecastEvaluation(
            forecast.prediction_id, EvaluationStatus.INVALID, None, None,
            "candles must be strictly increasing with no duplicates",
        )

    anchor_index = next((i for i, stamp in enumerate(stamps) if stamp == anchor_at), None)
    if anchor_index is None:
        return ForecastEvaluation(
            forecast.prediction_id, EvaluationStatus.INVALID, None, None,
            "exact reference candle is missing",
        )
    anchor = normalized[anchor_index][1]
    if anchor.close != forecast.reference_price:
        return ForecastEvaluation(
            forecast.prediction_id, EvaluationStatus.INVALID, None, None,
            "reference price does not match reference candle close",
        )

    anchor_close_at = anchor_at + interval
    created_at = forecast.created_at.astimezone(timezone.utc)
    if created_at < anchor_close_at:
        return ForecastEvaluation(
            forecast.prediction_id, EvaluationStatus.INVALID, None, None,
            "forecast was created before reference candle close",
        )

    if created_at >= target_close_at:
        return ForecastEvaluation(
            forecast.prediction_id, EvaluationStatus.INVALID, None, target_close_at,
            "forecast was created at or after its target candle close",
        )

    by_timestamp = {stamp: candle for stamp, candle in normalized}
    for offset in range(1, forecast.horizon_bars + 1):
        expected = anchor_at + interval * offset
        if expected not in by_timestamp:
            latest = stamps[-1]
            expected_close = expected + interval
            status = (
                EvaluationStatus.INVALID
                if latest >= expected or as_of.astimezone(timezone.utc) >= expected_close
                else EvaluationStatus.PENDING
            )
            reason = (
                f"missing expected candle at {expected.isoformat()}"
                if status == EvaluationStatus.INVALID
                else "target horizon candles have not arrived yet"
            )
            return ForecastEvaluation(
                forecast.prediction_id, status, None, target_close_at, reason
            )

    if as_of.astimezone(timezone.utc) < target_close_at:
        return ForecastEvaluation(
            forecast.prediction_id, EvaluationStatus.PENDING, None, target_close_at,
            "target candle has not fully closed as of snapshot time",
        )

    target = by_timestamp[target_open_at]
    outcome = label_forward_outcome(
        forecast,
        evaluated_at=target_close_at,
        exit_price=target.close,
        neutral_band_bps=neutral_band_bps,
    )
    return ForecastEvaluation(
        forecast.prediction_id, EvaluationStatus.READY, outcome, target_close_at,
        "evaluated on exact contiguous horizon candle",
    )
