"""Conservative order-book execution estimates for paper backtests.

This module estimates market-order VWAP by sweeping visible book levels. It is
not an exchange fill simulator: hidden liquidity, queue priority, latency,
market movement and venue-specific contract rules are not modeled.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Iterable

D = Decimal


class OrderSide(str, Enum):
    BUY = "buy"
    SELL = "sell"


class InsufficientBookDepth(ValueError):
    """Raised when visible book liquidity cannot fill the requested quantity."""


@dataclass(frozen=True, slots=True)
class BookLevel:
    price: Decimal
    quantity: Decimal

    def __post_init__(self) -> None:
        _positive("level price", self.price)
        _positive("level quantity", self.quantity)


@dataclass(frozen=True, slots=True)
class OrderBookSnapshot:
    timestamp: datetime
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]

    def __post_init__(self) -> None:
        _aware("book timestamp", self.timestamp)
        if not self.bids or not self.asks:
            raise ValueError("both bid and ask sides must be non-empty")
        if any(not isinstance(level, BookLevel) for level in (*self.bids, *self.asks)):
            raise TypeError("book sides must contain BookLevel instances")
        if any(a.price >= b.price for a, b in zip(self.bids, self.bids[1:])):
            raise ValueError("bids must be strictly descending")
        if any(a.price <= b.price for a, b in zip(self.asks, self.asks[1:])):
            raise ValueError("asks must be strictly ascending")
        if self.bids[0].price >= self.asks[0].price:
            raise ValueError("crossed or locked order book is invalid")


@dataclass(frozen=True, slots=True)
class ExecutionEstimate:
    side: OrderSide
    requested_quantity: Decimal
    filled_quantity: Decimal
    fully_filled: bool
    mid_price: Decimal
    estimated_vwap: Decimal
    executed_notional: Decimal
    fee_estimate: Decimal
    slippage_cost: Decimal
    slippage_bps: Decimal
    book_age_seconds: Decimal
    levels_consumed: int


def _positive(name: str, value: Decimal) -> None:
    if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
        raise ValueError(f"{name} must be a finite positive Decimal")


def _aware(name: str, value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def estimate_market_order(
    *,
    side: OrderSide,
    quantity: Decimal,
    book: OrderBookSnapshot,
    now: datetime,
    fee_rate: Decimal,
    contract_multiplier: Decimal = D("1"),
    max_book_age_seconds: Decimal = D("2"),
    require_full_fill: bool = True,
) -> ExecutionEstimate:
    """Sweep asks for buys or bids for sells and estimate visible-book VWAP.

    Slippage is measured from the contemporaneous mid-price and therefore
    includes spread crossing plus depth impact. Do not add a separate half-spread
    charge to this estimate or it will be double-counted.
    """
    if not isinstance(side, OrderSide):
        raise TypeError("side must be OrderSide")
    _positive("quantity", quantity)
    _positive("contract_multiplier", contract_multiplier)
    if not isinstance(book, OrderBookSnapshot):
        raise TypeError("book must be OrderBookSnapshot")
    _aware("now", now)
    if now < book.timestamp:
        raise ValueError("book timestamp cannot be in the future")
    if not isinstance(fee_rate, Decimal) or not fee_rate.is_finite() or not D("0") <= fee_rate < D("0.05"):
        raise ValueError("fee_rate must be a finite Decimal in [0, 0.05)")
    if not isinstance(max_book_age_seconds, Decimal) or not max_book_age_seconds.is_finite() or max_book_age_seconds <= 0:
        raise ValueError("max_book_age_seconds must be finite and positive")
    if not isinstance(require_full_fill, bool):
        raise TypeError("require_full_fill must be bool")

    age = D(str((now - book.timestamp).total_seconds()))
    if age > max_book_age_seconds:
        raise ValueError("order book snapshot is stale")

    best_bid, best_ask = book.bids[0].price, book.asks[0].price
    mid = (best_bid + best_ask) / D("2")
    levels = book.asks if side == OrderSide.BUY else book.bids
    remaining = quantity
    filled = D("0")
    notional = D("0")
    consumed = 0
    for level in levels:
        take = min(remaining, level.quantity)
        if take > 0:
            filled += take
            notional += take * level.price * contract_multiplier
            remaining -= take
            consumed += 1
        if remaining == 0:
            break

    fully_filled = remaining == 0
    if require_full_fill and not fully_filled:
        raise InsufficientBookDepth(
            f"visible depth filled {filled} of {quantity}; refusing an assumed full fill"
        )
    if filled == 0:
        raise InsufficientBookDepth("no executable visible liquidity")

    vwap = notional / (filled * contract_multiplier)
    fee = notional * fee_rate
    slippage = abs(vwap - mid) * filled * contract_multiplier
    slippage_bps = abs(vwap - mid) / mid * D("10000")
    return ExecutionEstimate(
        side=side,
        requested_quantity=quantity,
        filled_quantity=filled,
        fully_filled=fully_filled,
        mid_price=mid,
        estimated_vwap=vwap,
        executed_notional=notional,
        fee_estimate=fee,
        slippage_cost=slippage,
        slippage_bps=slippage_bps,
        book_age_seconds=age,
        levels_consumed=consumed,
    )
