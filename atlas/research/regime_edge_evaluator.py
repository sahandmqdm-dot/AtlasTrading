"""Regime-segmented trade edge diagnostics. Research-only; never authorizes execution."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from math import isfinite, sqrt
from statistics import mean, pstdev



@dataclass(frozen=True, slots=True)
class RegimeTradeObservation:
    timestamp: str
    regime: str
    net_pnl: float
    notional: float


@dataclass(frozen=True, slots=True)
class RegimeEdgeMetrics:
    regime: str
    sample_count: int
    net_pnl: float
    expectancy: float
    win_rate_pct: float
    profit_factor: float
    sharpe_per_trade: float
    max_drawdown_pct: float
    sufficient_sample: bool
    early_expectancy: float = 0.0
    late_expectancy: float = 0.0
    edge_decay_pct: float | None = None


@dataclass(frozen=True, slots=True)
class RegimeEdgeReport:
    status: str
    total_samples: int
    minimum_samples: int
    regimes: tuple[RegimeEdgeMetrics, ...]
    reasons: tuple[str, ...]
    advisory_only: bool = True
    live_execution_authorized: bool = False


def _metrics(regime: str, observations: list[RegimeTradeObservation], min_samples: int) -> RegimeEdgeMetrics:
    if not observations:
        return RegimeEdgeMetrics(regime, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, False)
    observations = sorted(observations, key=lambda item: datetime.fromisoformat(item.timestamp))
    pnls = [float(item.net_pnl) for item in observations]
    returns = [float(item.net_pnl) / float(item.notional) for item in observations]
    wins = [value for value in pnls if value > 0]
    losses = [value for value in pnls if value < 0]
    gross_win, gross_loss = sum(wins), abs(sum(losses))
    pf = gross_win / gross_loss if gross_loss else (float('inf') if gross_win else 0.0)
    deviation = pstdev(returns) if len(returns) > 1 else 0.0
    sharpe = mean(returns) / deviation if deviation > 0 else 0.0
    equity = peak = 100.0
    max_dd = 0.0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak * 100 if peak > 0 else 100.0)
    split = max(1, len(pnls) // 2)
    early = mean(pnls[:split])
    late = mean(pnls[split:]) if len(pnls) > split else early
    decay = ((early - late) / abs(early) * 100) if early > 0 else None
    return RegimeEdgeMetrics(regime, len(pnls), sum(pnls), mean(pnls),
        len(wins) / len(pnls) * 100, pf, sharpe, max_dd, len(pnls) >= min_samples,
        early, late, decay)


def evaluate_regime_edge(observations, *, minimum_samples: int = 30,
                        required_regimes: tuple[str, ...] = ('TREND', 'RANGE', 'HIGH_VOLATILITY')) -> RegimeEdgeReport:
    """Compute per-regime realized metrics; missing/undersampled regimes fail closed."""
    if isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int) or minimum_samples < 2:
        raise ValueError('minimum_samples must be an integer >= 2')
    if not isinstance(required_regimes, (tuple, list)) or not required_regimes or any(not isinstance(r, str) or not r.strip() for r in required_regimes):
        raise ValueError('required_regimes must be non-empty regime labels')
    rows = list(observations)
    if any(not isinstance(row, RegimeTradeObservation) for row in rows):
        raise TypeError('observations must contain RegimeTradeObservation')
    parsed_times = []
    for row in rows:
        try:
            parsed = datetime.fromisoformat(row.timestamp)
        except (TypeError, ValueError):
            raise ValueError('timestamps must be ISO-8601') from None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError('timestamps must be timezone-aware')
        parsed_times.append(parsed)
    if len(set(parsed_times)) != len(parsed_times):
        raise ValueError('duplicate observation timestamps are not allowed')
    if any(not row.timestamp or not row.regime.strip() or isinstance(row.net_pnl, bool) or not isfinite(float(row.net_pnl)) or isinstance(row.notional, bool) or not isfinite(float(row.notional)) or float(row.notional) <= 0 for row in rows):
        raise ValueError('observations contain invalid timestamp, regime, pnl or notional')
    grouped: dict[str, list[RegimeTradeObservation]] = {}
    for row in rows:
        grouped.setdefault(row.regime.strip().upper(), []).append(row)
    report_rows = tuple(_metrics(name, grouped.get(name, []), minimum_samples) for name in sorted(set(required_regimes) | set(grouped)))
    reasons = tuple(f'{row.regime}: {row.sample_count} samples below minimum {minimum_samples}' for row in report_rows if row.regime in {r.upper() for r in required_regimes} and not row.sufficient_sample)
    status = 'INSUFFICIENT_EVIDENCE' if reasons else 'RESEARCH_READY'
    return RegimeEdgeReport(status, len(rows), minimum_samples, report_rows, reasons)
