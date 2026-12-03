"""Risk-adjusted metrics for an ordered series of net period returns.

Input returns must already include execution fees, funding and slippage.
This module does not infer fills, resample irregular trade events, or annualize
trade-by-trade returns; callers must provide equally spaced portfolio periods.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite, sqrt
from statistics import mean, stdev
from typing import Iterable


@dataclass(frozen=True, slots=True)
class BacktestMetrics:
    period_count: int
    total_return_pct: float
    annualized_sharpe: float | None
    annualized_sortino: float | None
    max_drawdown_pct: float
    profit_factor: float | None
    win_rate: float
    ending_equity: float


def calculate_backtest_metrics(
    net_period_returns: Iterable[float],
    *,
    initial_equity: float,
    periods_per_year: int,
    risk_free_rate_per_period: float = 0.0,
    minimum_acceptable_return_per_period: float = 0.0,
) -> BacktestMetrics:
    """Calculate metrics from chronological, equally spaced net returns.

    Returns are fractions (0.01 = +1%), not percentage points. Drawdown uses
    compounded equity and a running peak. Profit factor sums positive period
    returns divided by the absolute sum of negative period returns.
    """
    if isinstance(initial_equity, bool) or not isinstance(initial_equity, (int, float)):
        raise TypeError("initial_equity must be numeric")
    if not isfinite(initial_equity) or initial_equity <= 0:
        raise ValueError("initial_equity must be finite and positive")
    if isinstance(periods_per_year, bool) or not isinstance(periods_per_year, int) or periods_per_year < 1:
        raise ValueError("periods_per_year must be a positive integer")
    for name, value in (
        ("risk_free_rate_per_period", risk_free_rate_per_period),
        ("minimum_acceptable_return_per_period", minimum_acceptable_return_per_period),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
            raise ValueError(f"{name} must be finite numeric")

    returns = list(net_period_returns)
    if not returns:
        raise ValueError("at least one net period return is required")
    for index, value in enumerate(returns):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
            raise ValueError(f"return at index {index} must be finite numeric")
        if value < -1.0:
            raise ValueError(f"return at index {index} cannot be below -100%")

    equity = float(initial_equity)
    peak = equity
    max_drawdown = 0.0
    period_pnls: list[float] = []
    for value in returns:
        period_pnls.append(equity * float(value))
        equity *= 1.0 + float(value)
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - equity) / peak)

    excess = [float(value) - risk_free_rate_per_period for value in returns]
    sharpe = None
    if len(excess) >= 2:
        volatility = stdev(excess)
        if volatility > 0:
            sharpe = mean(excess) / volatility * sqrt(periods_per_year)

    downside = [
        min(float(value) - minimum_acceptable_return_per_period, 0.0)
        for value in returns
    ]
    downside_deviation = sqrt(sum(value * value for value in downside) / len(downside))
    sortino = None
    if downside_deviation > 0:
        sortino = (
            mean(float(value) - minimum_acceptable_return_per_period for value in returns)
            / downside_deviation
            * sqrt(periods_per_year)
        )

    positive = sum(value for value in period_pnls if value > 0)
    negative = abs(sum(value for value in period_pnls if value < 0))
    profit_factor = positive / negative if negative > 0 else None

    return BacktestMetrics(
        period_count=len(returns),
        total_return_pct=(equity / initial_equity - 1.0) * 100.0,
        annualized_sharpe=sharpe,
        annualized_sortino=sortino,
        max_drawdown_pct=max_drawdown * 100.0,
        profit_factor=profit_factor,
        win_rate=sum(value > 0 for value in returns) / len(returns),
        ending_equity=equity,
    )
