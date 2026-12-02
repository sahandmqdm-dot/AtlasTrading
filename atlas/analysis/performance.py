"""Leakage-aware descriptive performance metrics for forecast agents.

These metrics rank historical research forecasts; they are not probabilities and
must not directly authorize orders. Input outcomes must already be aligned to the
forecast's declared horizon by the data/persistence layer.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from math import sqrt
from statistics import fmean
from typing import Iterable

from atlas.analysis.forecast_ledger import (
    ForecastOutcome,
    ForecastRecord,
    OutcomeLabel,
)


@dataclass(frozen=True, slots=True)
class AgentPerformance:
    agent: str
    symbol: str
    source: str
    regime: str
    timeframe: str
    sample_count: int
    decisive_count: int
    coverage: float
    win_rate: float | None
    mean_directional_return_pct: float
    mean_win_return_pct: float | None
    mean_loss_return_pct: float | None
    expectancy_pct: float
    win_rate_wilson_lower: float | None
    qualified: bool


def _wilson_lower_bound(wins: int, trials: int, z: float = 1.96) -> float:
    """95% Wilson lower confidence bound for a binomial win rate."""
    if trials <= 0:
        raise ValueError("trials must be positive")
    p = wins / trials
    z2 = z * z
    denominator = 1.0 + z2 / trials
    center = p + z2 / (2.0 * trials)
    margin = z * sqrt((p * (1.0 - p) + z2 / (4.0 * trials)) / trials)
    return max(0.0, (center - margin) / denominator)


def evaluate_agent_performance(
    forecasts: Iterable[ForecastRecord],
    outcomes: Iterable[ForecastOutcome],
    *,
    as_of: datetime,
    min_samples: int = 30,
) -> tuple[AgentPerformance, ...]:
    """Aggregate only outcomes observable by as_of, grouped by agent/regime/timeframe.

    Win rate excludes NEUTRAL outcomes. Coverage reports the fraction of all
    observations that were decisive. Expectancy is the mean directional price
    return over all observations, including neutral ones. No fee/funding/slippage
    is deducted here; this is forecast evaluation, not trade PnL.
    """
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    if isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 1:
        raise ValueError("min_samples must be a positive integer")

    forecast_by_id: dict[str, ForecastRecord] = {}
    for forecast in forecasts:
        if forecast.prediction_id in forecast_by_id:
            raise ValueError(f"duplicate prediction_id: {forecast.prediction_id}")
        forecast_by_id[forecast.prediction_id] = forecast

    outcome_by_id: dict[str, ForecastOutcome] = {}
    for outcome in outcomes:
        if outcome.prediction_id in outcome_by_id:
            raise ValueError(f"duplicate outcome prediction_id: {outcome.prediction_id}")
        forecast = forecast_by_id.get(outcome.prediction_id)
        if forecast is None:
            raise ValueError(f"outcome has no matching forecast: {outcome.prediction_id}")
        if outcome.evaluated_at < forecast.created_at:
            raise ValueError("outcome cannot precede forecast creation")
        outcome_by_id[outcome.prediction_id] = outcome

    grouped: dict[tuple[str, str, str, str, str], list[tuple[ForecastOutcome, ForecastRecord]]] = {}
    for prediction_id, outcome in outcome_by_id.items():
        if outcome.evaluated_at > as_of:
            continue
        forecast = forecast_by_id[prediction_id]
        key = (forecast.agent, forecast.symbol, forecast.source, forecast.regime, forecast.timeframe)
        grouped.setdefault(key, []).append((outcome, forecast))

    reports: list[AgentPerformance] = []
    for (agent, symbol, source, regime, timeframe), rows in sorted(grouped.items()):
        returns = [float(outcome.directional_return_pct) for outcome, _ in rows]
        decisive = [
            outcome for outcome, _ in rows
            if outcome.label in (OutcomeLabel.WIN, OutcomeLabel.LOSS)
        ]
        wins = sum(outcome.label == OutcomeLabel.WIN for outcome in decisive)
        win_returns = [
            float(outcome.directional_return_pct)
            for outcome, _ in rows if outcome.label == OutcomeLabel.WIN
        ]
        loss_returns = [
            float(outcome.directional_return_pct)
            for outcome, _ in rows if outcome.label == OutcomeLabel.LOSS
        ]
        count = len(rows)
        decisive_count = len(decisive)
        reports.append(
            AgentPerformance(
                agent=agent,
                symbol=symbol,
                source=source,
                regime=regime,
                timeframe=timeframe,
                sample_count=count,
                decisive_count=decisive_count,
                coverage=decisive_count / count,
                win_rate=(wins / decisive_count) if decisive_count else None,
                mean_directional_return_pct=fmean(returns),
                mean_win_return_pct=fmean(win_returns) if win_returns else None,
                mean_loss_return_pct=fmean(loss_returns) if loss_returns else None,
                expectancy_pct=fmean(returns),
                win_rate_wilson_lower=(
                    _wilson_lower_bound(wins, decisive_count) if decisive_count else None
                ),
                qualified=count >= min_samples and decisive_count >= min_samples,
            )
        )
    return tuple(reports)
