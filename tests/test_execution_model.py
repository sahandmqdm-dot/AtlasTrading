from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from atlas.analysis.execution_model import (
    BookLevel,
    InsufficientBookDepth,
    OrderBookSnapshot,
    OrderSide,
    estimate_market_order,
)


NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def book(*, age_seconds=0):
    return OrderBookSnapshot(
        timestamp=NOW - timedelta(seconds=age_seconds),
        bids=(BookLevel(D("99"), D("2")), BookLevel(D("98"), D("3"))),
        asks=(BookLevel(D("101"), D("1")), BookLevel(D("102"), D("3"))),
    )


def test_buy_sweeps_ask_levels_and_includes_spread_and_depth_impact():
    result = estimate_market_order(
        side=OrderSide.BUY,
        quantity=D("2"),
        book=book(),
        now=NOW,
        fee_rate=D("0.001"),
    )
    assert result.fully_filled
    assert result.estimated_vwap == D("101.5")
    assert result.mid_price == D("100")
    assert result.executed_notional == D("203")
    assert result.fee_estimate == D("0.203")
    assert result.slippage_cost == D("3")
    assert result.levels_consumed == 2


def test_sell_sweeps_bid_levels_in_descending_order():
    result = estimate_market_order(
        side=OrderSide.SELL,
        quantity=D("3"),
        book=book(),
        now=NOW,
        fee_rate=D("0"),
    )
    assert result.estimated_vwap == D("98.66666666666666666666666667")
    assert result.filled_quantity == D("3")


def test_insufficient_depth_fails_closed_by_default():
    with pytest.raises(InsufficientBookDepth):
        estimate_market_order(
            side=OrderSide.BUY,
            quantity=D("10"),
            book=book(),
            now=NOW,
            fee_rate=D("0"),
        )


def test_partial_fill_can_be_explicitly_requested():
    result = estimate_market_order(
        side=OrderSide.BUY,
        quantity=D("10"),
        book=book(),
        now=NOW,
        fee_rate=D("0"),
        require_full_fill=False,
    )
    assert not result.fully_filled
    assert result.filled_quantity == D("4")


def test_stale_or_future_book_is_rejected():
    with pytest.raises(ValueError, match="stale"):
        estimate_market_order(
            side=OrderSide.BUY, quantity=D("1"), book=book(age_seconds=3),
            now=NOW, fee_rate=D("0"),
        )
    future = OrderBookSnapshot(
        timestamp=NOW + timedelta(seconds=1),
        bids=book().bids, asks=book().asks,
    )
    with pytest.raises(ValueError, match="future"):
        estimate_market_order(
            side=OrderSide.BUY, quantity=D("1"), book=future,
            now=NOW, fee_rate=D("0"),
        )


def test_invalid_or_crossed_order_book_is_rejected():
    with pytest.raises(ValueError, match="crossed"):
        OrderBookSnapshot(
            timestamp=NOW,
            bids=(BookLevel(D("101"), D("1")),),
            asks=(BookLevel(D("100"), D("1")),),
        )
    with pytest.raises(ValueError):
        BookLevel(D("0"), D("1"))
