"""Immutable forecast/outcome contracts for leakage-aware agent calibration.

This module deliberately provides domain contracts, not persistence or probability
calibration. Agent strength is a ranking signal, not a calibrated probability.
Outcome labels are price-direction labels only; fees, funding and slippage belong
in the execution/backtest PnL model.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum


class ForecastDirection(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"


class OutcomeLabel(StrEnum):
    WIN = "WIN"
    LOSS = "LOSS"
    NEUTRAL = "NEUTRAL"


@dataclass(frozen=True, slots=True)
class ForecastRecord:
    """One immutable agent forecast tied to a specific future evaluation horizon."""

    prediction_id: str
    symbol: str
    timeframe: str
    source: str
    agent: str
    direction: ForecastDirection
    strength: float
    regime: str
    created_at: datetime
    horizon_bars: int
    reference_price: Decimal
    strategy_version: str
    reference_candle_at: datetime | None = None

    def __post_init__(self) -> None:
        for name in (
            "prediction_id", "symbol", "timeframe", "source", "agent",
            "regime", "strategy_version",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(self.direction, ForecastDirection):
            raise TypeError("direction must be ForecastDirection")
        if isinstance(self.strength, bool) or not isinstance(self.strength, (int, float)):
            raise TypeError("strength must be numeric")
        if not 0.0 <= float(self.strength) <= 1.0:
            raise ValueError("strength must be between 0 and 1")
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware")
        if self.reference_candle_at is not None and (
            self.reference_candle_at.tzinfo is None or self.reference_candle_at.utcoffset() is None
        ):
            raise ValueError("reference_candle_at must be timezone-aware when provided")
        if isinstance(self.horizon_bars, bool) or not isinstance(self.horizon_bars, int):
            raise TypeError("horizon_bars must be an integer")
        if self.horizon_bars <= 0:
            raise ValueError("horizon_bars must be positive")
        if not isinstance(self.reference_price, Decimal):
            raise TypeError("reference_price must be Decimal")
        if not self.reference_price.is_finite() or self.reference_price <= 0:
            raise ValueError("reference_price must be finite and positive")


@dataclass(frozen=True, slots=True)
class ForecastOutcome:
    """Price-only realized outcome; not a net trading PnL."""

    prediction_id: str
    evaluated_at: datetime
    exit_price: Decimal
    market_return_pct: Decimal
    directional_return_pct: Decimal
    label: OutcomeLabel

    def __post_init__(self) -> None:
        if not self.prediction_id.strip():
            raise ValueError("prediction_id must be non-empty")
        if self.evaluated_at.tzinfo is None or self.evaluated_at.utcoffset() is None:
            raise ValueError("evaluated_at must be timezone-aware")
        for name in ("exit_price", "market_return_pct", "directional_return_pct"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
        if self.exit_price <= 0:
            raise ValueError("exit_price must be positive")
        if not isinstance(self.label, OutcomeLabel):
            raise TypeError("label must be OutcomeLabel")


def label_forward_outcome(
    forecast: ForecastRecord,
    *,
    evaluated_at: datetime,
    exit_price: Decimal,
    neutral_band_bps: Decimal = Decimal("0"),
) -> ForecastOutcome:
    """Label the forecast at its predeclared horizon using only the supplied exit.

    Callers must select the close exactly horizon_bars after created_at/reference
    candle, and must not evaluate before that horizon. This function cannot infer
    candle alignment or prevent a caller from supplying a future-inconsistent row.
    """
    if evaluated_at.tzinfo is None or evaluated_at.utcoffset() is None:
        raise ValueError("evaluated_at must be timezone-aware")
    if evaluated_at <= forecast.created_at:
        raise ValueError("evaluated_at must be later than forecast creation")
    if not isinstance(exit_price, Decimal) or not exit_price.is_finite() or exit_price <= 0:
        raise ValueError("exit_price must be a finite positive Decimal")
    if (
        not isinstance(neutral_band_bps, Decimal)
        or not neutral_band_bps.is_finite()
        or neutral_band_bps < 0
    ):
        raise ValueError("neutral_band_bps must be a finite non-negative Decimal")

    market_return = (exit_price / forecast.reference_price - Decimal("1")) * Decimal("100")
    direction_sign = Decimal("1") if forecast.direction == ForecastDirection.LONG else Decimal("-1")
    directional_return = market_return * direction_sign
    neutral_band_pct = neutral_band_bps / Decimal("100")
    if directional_return > neutral_band_pct:
        label = OutcomeLabel.WIN
    elif directional_return < -neutral_band_pct:
        label = OutcomeLabel.LOSS
    else:
        label = OutcomeLabel.NEUTRAL

    return ForecastOutcome(
        prediction_id=forecast.prediction_id,
        evaluated_at=evaluated_at,
        exit_price=exit_price,
        market_return_pct=market_return,
        directional_return_pct=directional_return,
        label=label,
    )
