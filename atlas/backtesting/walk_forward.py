from dataclasses import dataclass, replace

from atlas.backtesting.engine import (
    BacktestResult,
    _result,
    calculate_max_drawdown,
    run_backtest,
)
from atlas.market_data.base import OHLCV
from atlas.trading.models import RiskParameters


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


@dataclass(frozen=True, slots=True)
class WalkForwardResult:
    windows: tuple[WalkForwardWindow, ...]
    aggregate: BacktestResult
    train_size: int
    test_size: int
    step_size: int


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
) -> WalkForwardResult:
    """Fit brackets on each past window, then test only on the immediately following OOS block."""
    rows = sorted(candles, key=lambda c: c.timestamp)
    step = test_size if step_size is None else step_size
    if train_size < 55 or test_size < 10 or step < test_size:
        raise ValueError(
            "Require train>=55, test>=10 and step>=test to avoid overlapping OOS blocks"
        )
    if len({c.timestamp for c in rows}) != len(rows):
        raise ValueError("Duplicate timestamps are not allowed")
    if len(rows) < train_size + test_size:
        raise ValueError("Not enough candles for a walk-forward window")
    base = parameters or RiskParameters()
    base.validate()
    windows = []
    all_trades = []
    start = train_size
    while start + test_size <= len(rows):
        train = rows[start - train_size : start]
        test = rows[start : start + test_size]
        selected, train_pnl = _fit_parameters(train, base, funding_rate_by_timestamp)
        # Include past candles solely for indicator warm-up. Entries begin at OOS index.
        result = run_backtest(
            train + test,
            parameters=selected,
            start_index=train_size - 1,
            funding_rate_by_timestamp=funding_rate_by_timestamp,
        )
        windows.append(
            WalkForwardWindow(
                train[0].timestamp.isoformat(),
                train[-1].timestamp.isoformat(),
                test[0].timestamp.isoformat(),
                test[-1].timestamp.isoformat(),
                result,
                selected.atr_multiple_stop,
                selected.reward_risk_ratio,
                train_pnl,
            )
        )
        all_trades.extend(result.trades)
        start += step
    aggregate = _result(
        all_trades,
        calculate_max_drawdown(all_trades, base.fixed_quote_notional),
    )
    return WalkForwardResult(tuple(windows), aggregate, train_size, test_size, step)
