"""Evaluate archived Atlas decisions against subsequent observed candles (research only)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from math import sqrt


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    decision_id: int
    symbol: str
    timeframe: str
    timestamp: datetime
    price: float
    direction: str


@dataclass(frozen=True, slots=True)
class Evaluation:
    decision_id: int
    horizon: int
    entry: float
    exit: float
    return_pct: float
    mfe_pct: float
    mae_pct: float
    correct: bool


@dataclass(frozen=True, slots=True)
class ValidationSummary:
    horizon: int
    samples: int
    correct: int
    accuracy_pct: float
    wilson_lower_pct: float
    mean_return_pct: float
    median_return_pct: float
    max_drawdown_pct: float
    evaluations: tuple[Evaluation, ...]
    pending: int
    scope: str = "Historical decision diagnostics; not a predictive probability or execution model."


def _wilson_lower(wins: int, n: int, z: float = 1.96) -> float:
    if n <= 0:
        return 0.0
    p = wins / n
    den = 1 + z * z / n
    center = p + z * z / (2 * n)
    margin = z * sqrt((p * (1 - p) + z * z / (4 * n)) / n)
    return max(0.0, (center - margin) / den)


def evaluate_decisions(
    records: Iterable[DecisionRecord],
    candles_by_key: dict[tuple[str, str], list],
    *,
    horizons: tuple[int, ...] = (1, 4, 16),
) -> tuple[ValidationSummary, ...]:
    """Evaluate LONG/SHORT decisions at future closes; require strictly later candles.

    MFE/MAE use subsequent candle high/low. This is descriptive price movement,
    not tradable PnL: no fees, funding, slippage, latency or fill assumptions.
    """
    if not horizons or any(
        isinstance(h, bool) or not isinstance(h, int) or h < 1 for h in horizons
    ):
        raise ValueError("horizons must be positive integers")
    if len(set(horizons)) != len(horizons):
        raise ValueError("horizons must be unique")
    rows = tuple(records)
    if any(r.direction not in {"LONG", "SHORT"} or r.price <= 0 for r in rows):
        raise ValueError("invalid decision direction or price")
    all_summaries = []
    for h in horizons:
        evals = []
        pending = 0
        for r in rows:
            if (
                not isinstance(r.timestamp, datetime)
                or r.timestamp.tzinfo is None
                or r.timestamp.utcoffset() is None
            ):
                raise ValueError("decision timestamps must be timezone-aware")
            candles = sorted(
                candles_by_key.get((r.symbol, r.timeframe), ()), key=lambda c: c.timestamp
            )
            future = [c for c in candles if c.timestamp > r.timestamp]
            if len(future) < h:
                pending += 1
                continue
            path = future[:h]
            if any(c.high < c.low or c.low <= 0 for c in path):
                raise ValueError("invalid future candle")
            exit_price = float(path[-1].close)
            raw = (exit_price / r.price - 1) * 100
            directed = raw if r.direction == "LONG" else -raw
            favorable = max(
                (float(c.high) / r.price - 1) * 100
                if r.direction == "LONG"
                else (r.price / float(c.low) - 1) * 100
                for c in path
            )
            adverse = max(
                (r.price / float(c.low) - 1) * 100
                if r.direction == "LONG"
                else (float(c.high) / r.price - 1) * 100
                for c in path
            )
            evals.append(
                Evaluation(
                    r.decision_id,
                    h,
                    r.price,
                    exit_price,
                    directed,
                    max(0.0, favorable),
                    max(0.0, adverse),
                    directed > 0,
                )
            )
        returns = [e.return_pct for e in evals]
        wins = sum(e.correct for e in evals)
        equity = peak = 1.0
        maxdd = 0.0
        for e in sorted(evals, key=lambda x: x.decision_id):
            equity *= 1 + e.return_pct / 100
            peak = max(peak, equity)
            maxdd = max(maxdd, (peak - equity) / peak * 100 if peak else 100)
        sorted_returns = sorted(returns)
        med = (
            0.0
            if not sorted_returns
            else (
                sorted_returns[(len(sorted_returns) - 1) // 2]
                if len(sorted_returns) % 2
                else (
                    sorted_returns[len(sorted_returns) // 2 - 1]
                    + sorted_returns[len(sorted_returns) // 2]
                )
                / 2
            )
        )
        all_summaries.append(
            ValidationSummary(
                h,
                len(evals),
                wins,
                100 * wins / len(evals) if evals else 0,
                _wilson_lower(wins, len(evals)) * 100,
                sum(returns) / len(returns) if returns else 0,
                med,
                maxdd,
                tuple(evals),
                pending,
            )
        )
    return tuple(all_summaries)
