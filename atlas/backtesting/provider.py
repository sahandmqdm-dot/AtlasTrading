"""Provider-backed backtest entry points with automatic realized funding history."""

from __future__ import annotations

from atlas.backtesting.engine import BacktestResult, run_backtest
from atlas.backtesting.walk_forward import WalkForwardResult, run_walk_forward
from atlas.market_data.base import OHLCV
from atlas.trading.models import RiskParameters


def run_backtest_with_exchange_funding(
    candles: list[OHLCV],
    provider,
    *,
    symbol: str | None = None,
    parameters: RiskParameters | None = None,
    start_index: int = 50,
) -> BacktestResult:
    """Fetch realized funding from the selected read-only provider before simulation."""
    if not candles:
        raise ValueError("candles are required")
    target_symbol = symbol or candles[0].symbol
    funding = provider.fetch_funding_rate_history(target_symbol, limit=100)
    if not funding:
        raise ValueError(
            "Provider returned no realized funding history; refusing zero-funding fallback"
        )
    return run_backtest(
        candles,
        parameters=parameters,
        funding_rate_by_timestamp=funding,
        start_index=start_index,
    )


def run_walk_forward_with_exchange_funding(
    candles: list[OHLCV],
    provider,
    *,
    symbol: str | None = None,
    train_size: int = 180,
    test_size: int = 60,
    step_size: int | None = None,
    parameters: RiskParameters | None = None,
) -> WalkForwardResult:
    """Fetch realized funding once and apply it consistently to train and OOS windows."""
    if not candles:
        raise ValueError("candles are required")
    target_symbol = symbol or candles[0].symbol
    funding = provider.fetch_funding_rate_history(target_symbol, limit=100)
    if not funding:
        raise ValueError(
            "Provider returned no realized funding history; refusing zero-funding fallback"
        )
    return run_walk_forward(
        candles,
        train_size=train_size,
        test_size=test_size,
        step_size=step_size,
        parameters=parameters,
        funding_rate_by_timestamp=funding,
    )
