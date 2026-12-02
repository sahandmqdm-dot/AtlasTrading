"""Provider-injected historical forecast evaluation orchestration.

The provider adapter must return OHLCV bars whose timestamps are candle-open times.
This layer intentionally does not guess pagination, exchange-specific parameters, or
nearest-bar substitutions. Provider/network errors propagate and remain distinct
from a genuinely missing historical candle.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from atlas.analysis.forecast_evaluator import (
    EvaluationStatus,
    ForecastEvaluation,
    evaluate_forecast,
)
from atlas.analysis.forecast_ledger import ForecastRecord
from atlas.analysis.performance import AgentPerformance, evaluate_agent_performance
from atlas.analysis.forecast_store import ForecastStore
from atlas.market_data.base import OHLCV


class HistoricalOHLCVFetcher(Protocol):
    """Fetch an inclusive candle-open range for one exact market instrument."""

    def __call__(
        self,
        *,
        symbol: str,
        timeframe: str,
        start: datetime,
        end: datetime,
    ) -> list[OHLCV]: ...


@dataclass(frozen=True, slots=True)
class HistoricalEvaluationResult:
    evaluation: ForecastEvaluation
    outcome_persisted: bool


class HistoricalOutcomeService:
    """Fetch exact history, evaluate at an as-of snapshot, and persist READY outcomes."""

    def __init__(
        self,
        *,
        fetch_history: HistoricalOHLCVFetcher,
        store: ForecastStore,
    ) -> None:
        self._fetch_history = fetch_history
        self._store = store

    def evaluate(
        self,
        forecast: ForecastRecord,
        *,
        as_of: datetime,
        neutral_band_bps=None,
    ) -> HistoricalEvaluationResult:
        if forecast.reference_candle_at is None:
            result = evaluate_forecast(forecast, [], as_of=as_of)
            return HistoricalEvaluationResult(result, False)

        # Fetch exactly the predeclared horizon. The provider owns pagination and
        # must preserve source identity; evaluator rejects mixed or misaligned bars.
        from atlas.analysis.forecast_evaluator import _timeframe_interval

        interval = _timeframe_interval(forecast.timeframe)
        start = forecast.reference_candle_at
        end = start + interval * forecast.horizon_bars
        candles = self._fetch_history(
            symbol=forecast.symbol,
            timeframe=forecast.timeframe,
            start=start,
            end=end,
        )
        kwargs = {"as_of": as_of}
        if neutral_band_bps is not None:
            kwargs["neutral_band_bps"] = neutral_band_bps
        result = evaluate_forecast(forecast, candles, **kwargs)
        persisted = False
        if result.status == EvaluationStatus.READY and result.outcome is not None:
            persisted = self._store.save_outcome(result.outcome)
        return HistoricalEvaluationResult(result, persisted)

    def performance_report(
        self, *, as_of: datetime, min_samples: int = 30
    ) -> tuple[AgentPerformance, ...]:
        """Build descriptive reports only from outcomes observable at the snapshot."""
        forecasts, outcomes = self._store.load_records(as_of=as_of)
        return evaluate_agent_performance(
            forecasts, outcomes, as_of=as_of, min_samples=min_samples
        )
