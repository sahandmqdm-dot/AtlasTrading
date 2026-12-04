from unittest.mock import Mock

import pytest
from test_trading_system import candles

from atlas.backtesting.provider import (
    run_backtest_with_exchange_funding,
    run_walk_forward_with_exchange_funding,
)


def test_provider_wrapper_fetches_realized_funding_for_backtest():
    rows = candles("up", 180)
    provider = Mock()
    provider.fetch_funding_rate_history.return_value = {
        row.timestamp.isoformat(): 0.0001 for row in rows
    }
    result = run_backtest_with_exchange_funding(rows, provider)
    provider.fetch_funding_rate_history.assert_called_once_with("BTC-USDT-SWAP", limit=100)
    assert result.funding > 0


def test_provider_wrapper_refuses_empty_funding_history():
    rows = candles("up", 180)
    provider = Mock()
    provider.fetch_funding_rate_history.return_value = {}
    with pytest.raises(ValueError, match="no realized funding history"):
        run_backtest_with_exchange_funding(rows, provider)


def test_walk_forward_wrapper_reuses_realized_funding_history():
    rows = candles("up", 180)
    provider = Mock()
    provider.fetch_funding_rate_history.return_value = {
        row.timestamp.isoformat(): 0.0001 for row in rows
    }
    result = run_walk_forward_with_exchange_funding(
        rows, provider, train_size=80, test_size=40, step_size=40
    )
    provider.fetch_funding_rate_history.assert_called_once()
    assert result.aggregate.funding > 0
