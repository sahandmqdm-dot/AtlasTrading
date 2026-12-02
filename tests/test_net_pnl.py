from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from atlas.analysis.forecast_ledger import ForecastDirection
from atlas.analysis.net_pnl import (
    ExecutionCostModel,
    FundingEvent,
    calculate_net_trade_pnl,
)


def _times():
    opened = datetime(2026, 1, 1, tzinfo=UTC)
    return opened, opened + timedelta(hours=8)


def test_long_net_pnl_deducts_two_sided_fees_slippage_and_paid_funding():
    opened, closed = _times()
    event = FundingEvent(opened + timedelta(hours=4), D("0.001"), D("110"))
    result = calculate_net_trade_pnl(
        direction=ForecastDirection.LONG, quantity=D("2"),
        entry_price=D("100"), exit_price=D("110"),
        opened_at=opened, closed_at=closed, funding_events=[event],
    )
    assert result.gross_pnl == D("20")
    assert result.entry_fee == D("0.1200")
    assert result.exit_fee == D("0.1320")
    assert result.entry_slippage_cost == D("0.1000")
    assert result.exit_slippage_cost == D("0.1100")
    assert result.funding_cashflow == D("-0.220")
    assert result.net_pnl == D("19.3180")
    assert result.funding_event_count == 1


def test_short_receives_positive_funding_and_loses_on_price_rise():
    opened, closed = _times()
    event = FundingEvent(opened + timedelta(hours=1), D("0.001"), D("100"))
    result = calculate_net_trade_pnl(
        direction=ForecastDirection.SHORT, quantity=D("1"),
        entry_price=D("100"), exit_price=D("105"),
        opened_at=opened, closed_at=closed, funding_events=[event],
        cost_model=ExecutionCostModel(
            entry_fee_rate=D("0"), exit_fee_rate=D("0"),
            entry_slippage_rate=D("0"), exit_slippage_rate=D("0"),
        ),
    )
    assert result.gross_pnl == D("-5")
    assert result.funding_cashflow == D("0.100")
    assert result.net_pnl == D("-4.900")


def test_funding_events_outside_half_open_holding_period_are_ignored():
    opened, closed = _times()
    events = [
        FundingEvent(opened - timedelta(seconds=1), D("0.01"), D("100")),
        FundingEvent(closed, D("0.01"), D("100")),
    ]
    result = calculate_net_trade_pnl(
        direction=ForecastDirection.LONG, quantity=D("1"),
        entry_price=D("100"), exit_price=D("100"),
        opened_at=opened, closed_at=closed, funding_events=events,
        cost_model=ExecutionCostModel(
            entry_fee_rate=D("0"), exit_fee_rate=D("0"),
            entry_slippage_rate=D("0"), exit_slippage_rate=D("0"),
        ),
    )
    assert result.funding_event_count == 0
    assert result.funding_cashflow == D("0")


def test_duplicate_funding_timestamps_are_rejected():
    opened, closed = _times()
    event = FundingEvent(opened + timedelta(hours=1), D("0.001"), D("100"))
    with pytest.raises(ValueError, match="duplicate"):
        calculate_net_trade_pnl(
            direction=ForecastDirection.LONG, quantity=D("1"),
            entry_price=D("100"), exit_price=D("101"),
            opened_at=opened, closed_at=closed,
            funding_events=[event, event],
        )


def test_naive_timestamps_and_negative_cost_rates_are_rejected():
    opened, closed = _times()
    with pytest.raises(ValueError, match="timezone-aware"):
        calculate_net_trade_pnl(
            direction=ForecastDirection.LONG, quantity=D("1"),
            entry_price=D("100"), exit_price=D("101"),
            opened_at=datetime(2026, 1, 1), closed_at=closed,
        )
    with pytest.raises(ValueError, match="supported range"):
        ExecutionCostModel(entry_fee_rate=D("-0.1"))
