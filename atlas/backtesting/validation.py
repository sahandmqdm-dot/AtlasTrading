"""Research-only strategy validation: walk-forward, costs, Monte Carlo and robustness."""

from __future__ import annotations

import random
from dataclasses import dataclass
from math import isfinite
from statistics import median

from atlas.backtesting.engine import (
    BacktestResult,
    _normalize_funding_events,
    _result,
    calculate_max_drawdown,
    run_backtest,
)
from atlas.backtesting.walk_forward import run_walk_forward
from atlas.market_data.base import OHLCV
from atlas.trading.models import RiskParameters


@dataclass(frozen=True, slots=True)
class ValidationReport:
    status: str
    reasons: tuple[str, ...]
    full_sample: BacktestResult
    walk_forward: BacktestResult
    positive_windows: int
    total_windows: int
    monte_carlo_median_return_pct: float
    monte_carlo_loss_probability_pct: float
    monte_carlo_dd95_pct: float
    funding_observations: int
    funding_coverage_pct: float
    parameter_stability: tuple[tuple[float, float, float], ...]
    validation_score: float


def _monte_carlo(trades, *, runs=2000, seed=42, starting_equity=100.0):
    """Bootstrap trade outcomes using fixed-notional, additive paper equity.

    This intentionally does not compound position size: every sampled trade is
    normalized to its own entry notional and applied to the same fixed quote
    notional. It remains an IID trade-order bootstrap, not a market simulator.
    """
    if isinstance(runs, bool) or not isinstance(runs, int) or runs < 1:
        raise ValueError("runs must be a positive integer")
    if not isfinite(float(starting_equity)) or starting_equity <= 0:
        raise ValueError("starting_equity must be finite and positive")
    if not trades:
        return 0.0, 100.0, 100.0
    returns = [
        float(t.net_pnl) / max(float(t.entry_price) * float(t.quantity), 1e-12) for t in trades
    ]
    if any(not isfinite(value) for value in returns):
        raise ValueError("Trade returns must be finite")
    rng = random.Random(seed)
    final_returns, drawdowns = [], []
    for _ in range(runs):
        equity = peak = float(starting_equity)
        maxdd = 0.0
        for _ in returns:
            equity += rng.choice(returns) * starting_equity
            peak = max(peak, equity)
            drawdown = 100.0 if peak <= 0 else (peak - equity) / peak * 100
            maxdd = max(maxdd, drawdown)
        final_returns.append((equity / starting_equity - 1) * 100)
        drawdowns.append(maxdd)
    final_returns.sort()
    drawdowns.sort()
    return (
        median(final_returns),
        sum(value < 0 for value in final_returns) / runs * 100,
        drawdowns[int(0.95 * (runs - 1))],
    )


def _funding_coverage(candles: list[OHLCV], rates: dict[str, float] | None):
    """Count valid settlements in-range, including timestamps between candle times.

    Coverage assumes an 8-hour funding schedule; symbols with a different schedule
    need schedule metadata rather than this default estimate.
    """
    rows = sorted(candles, key=lambda candle: candle.timestamp)
    if len(rows) < 2 or not rates:
        return 0, 0.0
    events = _normalize_funding_events(rates)
    start, end = rows[0].timestamp, rows[-1].timestamp
    observed = sum(start <= event_time <= end for event_time, _ in events)
    duration_hours = (end - start).total_seconds() / 3600
    expected_events = max(1, int(duration_hours / 8))
    coverage = min(100.0, observed / expected_events * 100.0)
    return observed, coverage


def _parameter_stability_oos(
    candles: list[OHLCV],
    base: RiskParameters,
    *,
    train_size: int,
    test_size: int,
    funding_rate_by_timestamp: dict[str, float] | None,
):
    """Compare fixed risk-bracket settings on identical non-overlapping OOS windows."""
    rows = sorted(candles, key=lambda candle: candle.timestamp)
    stability = []
    for stop in (1.5, 1.8, 2.2):
        for rr in (1.5, 2.0, 2.5):
            candidate = RiskParameters(
                atr_multiple_stop=stop,
                reward_risk_ratio=rr,
                max_atr_pct=base.max_atr_pct,
                fixed_quote_notional=base.fixed_quote_notional,
                max_leverage=base.max_leverage,
                fee_rate=base.fee_rate,
                slippage_rate=base.slippage_rate,
            )
            trades = []
            start = train_size
            while start + test_size <= len(rows):
                train = rows[start - train_size : start]
                test = rows[start : start + test_size]
                result = run_backtest(
                    train + test,
                    parameters=candidate,
                    start_index=train_size - 1,
                    funding_rate_by_timestamp=funding_rate_by_timestamp,
                )
                trades.extend(result.trades)
                start += test_size
            aggregate = _result(trades, calculate_max_drawdown(trades, base.fixed_quote_notional))
            stability.append((stop, rr, aggregate.profit_factor))
    return tuple(stability)


def validate_strategy(
    candles: list[OHLCV],
    *,
    parameters: RiskParameters | None = None,
    train_size=180,
    test_size=60,
    monte_carlo_runs=2000,
    min_trades=100,
    min_profit_factor=1.5,
    max_drawdown_pct=15,
    seed=42,
    funding_rate_by_timestamp: dict[str, float] | None = None,
) -> ValidationReport:
    p = parameters or RiskParameters()
    full = run_backtest(candles, parameters=p, funding_rate_by_timestamp=funding_rate_by_timestamp)
    wf = run_walk_forward(
        candles,
        train_size=train_size,
        test_size=test_size,
        parameters=p,
        funding_rate_by_timestamp=funding_rate_by_timestamp,
    )
    wins = sum(w.result.net_pnl > 0 for w in wf.windows)
    mc_med, mc_loss, mc_dd95 = _monte_carlo(
        wf.aggregate.trades,
        runs=monte_carlo_runs,
        seed=seed,
        starting_equity=p.fixed_quote_notional,
    )
    funding_observations, funding_coverage = _funding_coverage(candles, funding_rate_by_timestamp)
    stability = _parameter_stability_oos(
        candles,
        p,
        train_size=train_size,
        test_size=test_size,
        funding_rate_by_timestamp=funding_rate_by_timestamp,
    )
    reasons = []
    if not funding_rate_by_timestamp:
        reasons.append("Realized funding history unavailable; funding-completeness gate failed")
    elif funding_coverage < 80:
        reasons.append(
            f"Funding history coverage below 80% ({funding_coverage:.1f}% across candle range)"
        )
    total = wf.aggregate.trade_count
    pf = wf.aggregate.profit_factor
    if total < min_trades:
        reasons.append(f"Insufficient out-of-sample trades ({total}/{min_trades})")
    if wf.aggregate.net_pnl <= 0:
        reasons.append("Walk-forward net PnL is not positive")
    if pf < min_profit_factor:
        reasons.append(f"Walk-forward profit factor below threshold ({pf:.2f})")
    if wf.aggregate.max_drawdown_pct > max_drawdown_pct:
        reasons.append("Walk-forward drawdown exceeds limit")
    if not wf.windows or wins / max(len(wf.windows), 1) < 0.7:
        reasons.append("Less than 70% walk-forward windows profitable")
    if mc_med <= 0 or mc_loss >= 30:
        reasons.append(
            "Monte Carlo robustness gate failed: "
            "median must be positive and loss probability below 30%"
        )
    score = 0.0
    score += 20 if wf.aggregate.net_pnl > 0 else 0
    score += 15 if pf >= 1.5 else 8 if pf >= 1.2 else 0
    score += 15 if wf.aggregate.max_drawdown_pct <= max_drawdown_pct else 0
    score += 15 if total >= min_trades else 0
    score += (
        15
        if wf.windows and wins / len(wf.windows) >= 0.7
        else 8
        if wf.windows and wins / len(wf.windows) >= 0.6
        else 0
    )
    score += 10 if mc_med > 0 and mc_loss < 30 else 0
    nearby = [
        pfv
        for stop, rr, pfv in stability
        if abs(stop - p.atr_multiple_stop) <= 0.4 and abs(rr - p.reward_risk_ratio) <= 0.5
    ]
    stability_pass = bool(nearby) and sum(v > 1 for v in nearby) / len(nearby) >= 0.5
    score += 5 if stability_pass else 0
    score += 5 if total >= 200 else 0
    if not stability_pass:
        reasons.append("Parameter stability gate failed near the selected risk settings")
    status = "PAPER_APPROVED" if not reasons and score >= 80 else "RESEARCH"
    return ValidationReport(
        status,
        tuple(reasons) or ("All configured validation gates passed; paper trading only.",),
        full,
        wf.aggregate,
        wins,
        len(wf.windows),
        mc_med,
        mc_loss,
        mc_dd95,
        funding_observations,
        funding_coverage,
        tuple(stability),
        score,
    )
