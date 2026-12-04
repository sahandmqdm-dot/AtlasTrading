from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from math import isfinite


class Direction(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"


class PositionAction(StrEnum):
    OPEN_LONG = "OPEN_LONG"
    OPEN_SHORT = "OPEN_SHORT"
    HOLD_LONG = "HOLD_LONG"
    HOLD_SHORT = "HOLD_SHORT"
    CLOSE_LONG = "CLOSE_LONG"
    CLOSE_SHORT = "CLOSE_SHORT"
    REVERSE_TO_LONG = "REVERSE_TO_LONG"
    REVERSE_TO_SHORT = "REVERSE_TO_SHORT"
    NO_ACTION = "NO_ACTION"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True, slots=True)
class RiskParameters:
    atr_multiple_stop: float = 1.8
    reward_risk_ratio: float = 2.0
    max_atr_pct: float = 5.0
    fixed_quote_notional: float = 100.0
    max_leverage: float = 1.0
    fee_rate: float = 0.0005
    slippage_rate: float = 0.0005

    def validate(self):
        values = (
            self.atr_multiple_stop,
            self.reward_risk_ratio,
            self.max_atr_pct,
            self.fixed_quote_notional,
            self.max_leverage,
            self.fee_rate,
            self.slippage_rate,
        )
        finite_values = all(
            not isinstance(value, bool)
            and isinstance(value, (int, float))
            and isfinite(float(value))
            for value in values
        )
        if not finite_values:
            raise ValueError("Risk parameters must be finite numbers")
        if (
            min(
                self.atr_multiple_stop,
                self.reward_risk_ratio,
                self.max_atr_pct,
                self.fixed_quote_notional,
            )
            <= 0
        ):
            raise ValueError("Risk parameters must be positive")
        if self.max_leverage != 1.0:
            raise ValueError("Paper leverage is pinned to 1x")
        if not 0 <= self.fee_rate < 0.1 or not 0 <= self.slippage_rate < 0.1:
            raise ValueError("Invalid fee/slippage")


@dataclass(frozen=True, slots=True)
class TradeSignal:
    symbol: str
    timeframe: str
    timestamp: datetime
    direction: Direction | None
    confidence: float
    entry_price: float
    stop_loss: float | None
    take_profit: float | None
    reasons: tuple[str, ...] = ()
    valid: bool = True
    signal_id: str | None = None

    def __post_init__(self):
        if self.signal_id is not None and (
            not isinstance(self.signal_id, str) or not self.signal_id.strip()
            or len(self.signal_id.strip()) > 200
        ):
            raise ValueError("signal_id must be a non-empty string up to 200 characters")


@dataclass(frozen=True, slots=True)
class PaperPosition:
    position_id: int | None
    symbol: str
    timeframe: str
    direction: Direction
    quantity: float
    entry_price: float
    stop_loss: float
    take_profit: float
    opened_at: datetime
    status: str = "OPEN"


@dataclass(frozen=True, slots=True)
class PositionDecision:
    action: PositionAction
    reason: str
    close_price: float | None = None
