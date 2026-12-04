from dataclasses import dataclass, replace

from atlas.backtesting.engine import (
    BacktestResult,
    _result,
    calculate_max_drawdown,
    run_backtest,
)
from atlas.market_data.base import OHLCV
from atlas.trading.models import RiskParameters
from atlas.research.experiment_integrity import ExperimentIdentity, sha256_json


@dataclass(frozen=True, slots=True)
class WalkForwardWindow:
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    result: BacktestResult
    selected_atr_multiple: float
    selected_reward_risk: float
    training_net_pnl: float
    fold_fingerprint: str | None = None
    purge_bars: int = 0
    embargo_bars: int = 0
    purge_start: str | None = None
    purge_end: str | None = None
    embargo_start: str | None = None
    embargo_end: str | None = None


@dataclass(frozen=True, slots=True)
class WalkForwardResult:
    windows: tuple[WalkForwardWindow, ...]
    aggregate: BacktestResult
    train_size: int
    test_size: int
    step_size: int
    purge_bars: int = 0
    embargo_bars: int = 0


def _risk_adjusted_selection_key(
    result: BacktestResult, fixed_quote_notional: float, *, min_trades: int = 5
) -> tuple[bool, float, float, float, int]:
    """Score training candidates on normalized return, capped PF, Sharpe and drawdown."""
    if fixed_quote_notional <= 0:
        raise ValueError("fixed_quote_notional must be positive")
    if min_trades < 1:
        raise ValueError("min_trades must be positive")
    profit_factor = min(float(result.profit_factor), 3.0)
    sharpe = max(-3.0, min(3.0, float(result.sharpe_ratio))) / 3.0
    normalized_return = float(result.net_pnl) / float(fixed_quote_notional)
    drawdown_fraction = max(0.0, float(result.max_drawdown_pct)) / 100.0
    score = (
        0.25 * normalized_return
        + 0.25 * (profit_factor / 3.0)
        + 0.20 * sharpe
        - 0.10 * drawdown_fraction
    )
    return (
        result.trade_count >= min_trades,
        score,
        result.net_pnl,
        -result.max_drawdown_pct,
        result.trade_count,
    )


def _fit_parameters(
    train: list[OHLCV],
    base: RiskParameters,
    funding_rate_by_timestamp: dict[str, float] | None = None,
) -> tuple[RiskParameters, float]:
    """Select risk-bracket settings on training data only; no test rows enter fitting."""
    candidates = [
        replace(base, atr_multiple_stop=stop, reward_risk_ratio=rr)
        for stop in (1.5, 1.8, 2.2)
        for rr in (1.5, 2.0, 2.5)
    ]
    scored = [
        (
            run_backtest(
                train,
                parameters=candidate,
                funding_rate_by_timestamp=funding_rate_by_timestamp,
            ),
            candidate,
        )
        for candidate in candidates
    ]
    best_result, best_params = max(
        scored,
        key=lambda item: _risk_adjusted_selection_key(item[0], base.fixed_quote_notional),
    )
    return best_params, best_result.net_pnl


def run_walk_forward(
    candles: list[OHLCV],
    *,
    train_size: int = 180,
    test_size: int = 60,
    step_size: int | None = None,
    parameters: RiskParameters | None = None,
    funding_rate_by_timestamp: dict[str, float] | None = None,
    experiment_identity: ExperimentIdentity | None = None,
    experiment_registry=None,
    purge_bars: int = 0,
    embargo_bars: int = 0,
) -> WalkForwardResult:
    """Fit brackets on each past window, then test only on the immediately following OOS block."""
    raw_rows = list(candles)
    if any(c.timestamp.tzinfo is None or c.timestamp.utcoffset() is None for c in raw_rows):
        raise ValueError("All candle timestamps must be timezone-aware")
    rows = sorted(raw_rows, key=lambda c: c.timestamp)
    step = test_size if step_size is None else step_size
    if isinstance(purge_bars, bool) or not isinstance(purge_bars, int) or purge_bars < 0:
        raise ValueError("purge_bars must be a non-negative integer")
    if isinstance(embargo_bars, bool) or not isinstance(embargo_bars, int) or embargo_bars < 0:
        raise ValueError("embargo_bars must be a non-negative integer")
    excluded_gap = purge_bars + embargo_bars
    if train_size < 55 or test_size < 10 or step < test_size:
        raise ValueError(
            "Require train>=55, test>=10 and step>=test to avoid overlapping OOS blocks"
        )
    if len({c.timestamp for c in rows}) != len(rows):
        raise ValueError("Duplicate timestamps are not allowed")
    if any(c.timestamp.tzinfo is None or c.timestamp.utcoffset() is None for c in rows):
        raise ValueError("All candle timestamps must be timezone-aware")
    if rows and (len({c.symbol for c in rows}) != 1 or len({c.timeframe for c in rows}) != 1):
        raise ValueError("Walk-forward input must contain one symbol and timeframe")
    if rows and any(rows[i].timestamp >= rows[i + 1].timestamp for i in range(len(rows) - 1)):
        raise ValueError("Candle timestamps must be strictly increasing")
    if len(rows) < train_size + excluded_gap + test_size:
        raise ValueError("Not enough candles for a walk-forward window")
    base = parameters or RiskParameters()
    base.validate()
    interval_seconds = None
    if rows:
        from atlas.trading.backtest import _timeframe_seconds
        interval_seconds = _timeframe_seconds(rows[0].timeframe)
        for previous, current in zip(rows, rows[1:]):
            elapsed = (current.timestamp - previous.timestamp).total_seconds()
            if elapsed <= 0 or elapsed % interval_seconds != 0:
                raise ValueError("Candle timestamps must be aligned to timeframe intervals")
            if elapsed > interval_seconds:
                raise ValueError("Candle dataset contains gaps; refusing incomplete walk-forward windows")
    if experiment_identity is not None and not isinstance(experiment_identity, ExperimentIdentity):
        raise TypeError("experiment_identity must be an ExperimentIdentity")
    if experiment_registry is not None:
        from atlas.research.experiment_registry import ExperimentRegistry
        if not isinstance(experiment_registry, ExperimentRegistry):
            raise TypeError("experiment_registry must be an ExperimentRegistry")
        if experiment_identity is None:
            raise ValueError("experiment_identity is required when experiment_registry is supplied")
        experiment_registry.register(experiment_identity)
    windows = []
    all_trades = []
    start = train_size + excluded_gap
    while start + test_size <= len(rows):
        train_end = start - excluded_gap
        train = rows[train_end - train_size : train_end]
        purge_rows = rows[train_end : train_end + purge_bars]
        embargo_rows = rows[train_end + purge_bars : start]
        test = rows[start : start + test_size]
        if interval_seconds is not None and (test[0].timestamp - train[-1].timestamp).total_seconds() != (excluded_gap + 1) * interval_seconds:
            raise ValueError("Train/Test separation does not match purge and embargo configuration")
        selected, train_pnl = _fit_parameters(train, base, funding_rate_by_timestamp)
        # Include past candles solely for indicator warm-up. Entries begin at OOS index.
        result = run_backtest(
            train + test,
            parameters=selected,
            start_index=train_size - 1,
            funding_rate_by_timestamp=funding_rate_by_timestamp,
            experiment_identity=experiment_identity,
        )
        train_start = train[0].timestamp.isoformat()
        train_end = train[-1].timestamp.isoformat()
        test_start = test[0].timestamp.isoformat()
        test_end = test[-1].timestamp.isoformat()
        fold_fingerprint = sha256_json({
            "experiment_fingerprint": experiment_identity.fingerprint if experiment_identity else None,
            "train_start": train_start, "train_end": train_end,
            "test_start": test_start, "test_end": test_end,
            "selected_atr_multiple": selected.atr_multiple_stop,
            "selected_reward_risk": selected.reward_risk_ratio,
            "purge_bars": purge_bars, "embargo_bars": embargo_bars,
            "purge_start": purge_rows[0].timestamp.isoformat() if purge_rows else None,
            "purge_end": purge_rows[-1].timestamp.isoformat() if purge_rows else None,
            "embargo_start": embargo_rows[0].timestamp.isoformat() if embargo_rows else None,
            "embargo_end": embargo_rows[-1].timestamp.isoformat() if embargo_rows else None,
        })
        windows.append(
            WalkForwardWindow(
                train_start, train_end, test_start, test_end, result,
                selected.atr_multiple_stop, selected.reward_risk_ratio,
                train_pnl, fold_fingerprint, purge_bars, embargo_bars,
                purge_rows[0].timestamp.isoformat() if purge_rows else None,
                purge_rows[-1].timestamp.isoformat() if purge_rows else None,
                embargo_rows[0].timestamp.isoformat() if embargo_rows else None,
                embargo_rows[-1].timestamp.isoformat() if embargo_rows else None,
            )
        )
        all_trades.extend(result.trades)
        start += step
    aggregate = _result(
        all_trades,
        calculate_max_drawdown(all_trades, base.fixed_quote_notional),
    )
    if experiment_identity is not None:
        aggregate = replace(aggregate, experiment_fingerprint=experiment_identity.fingerprint)
    if experiment_registry is not None:
        experiment_registry.complete(experiment_identity.fingerprint, {
            "validation": "walk_forward",
            "window_count": len(windows),
            "purge_bars": purge_bars, "embargo_bars": embargo_bars,
            "trade_count": aggregate.trade_count,
            "net_pnl": aggregate.net_pnl,
            "win_rate": aggregate.win_rate,
            "profit_factor": aggregate.profit_factor if aggregate.profit_factor != float("inf") else None,
            "profit_factor_unbounded": aggregate.profit_factor == float("inf"),
            "positive_oos_windows": sum(window.result.net_pnl > 0 for window in windows),
            "fees": aggregate.fees,
            "funding": aggregate.funding,
            "max_drawdown_pct": aggregate.max_drawdown_pct,
            "windows": [{
                "train_start": window.train_start, "train_end": window.train_end,
                "test_start": window.test_start, "test_end": window.test_end,
                "selected_atr_multiple": window.selected_atr_multiple,
                "selected_reward_risk": window.selected_reward_risk,
                "training_net_pnl": window.training_net_pnl,
                "oos_net_pnl": window.result.net_pnl,
                "oos_trade_count": window.result.trade_count,
                "fold_fingerprint": window.fold_fingerprint,
                "purge_bars": window.purge_bars, "embargo_bars": window.embargo_bars,
                "purge_start": window.purge_start, "purge_end": window.purge_end,
                "embargo_start": window.embargo_start, "embargo_end": window.embargo_end,
            } for window in windows],
        })
    return WalkForwardResult(tuple(windows), aggregate, train_size, test_size, step, purge_bars, embargo_bars)
