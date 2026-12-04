"""Paper position state transitions with strict signal and price validation."""

from math import isfinite

from atlas.trading.models import (
    Direction,
    PaperPosition,
    PositionAction,
    PositionDecision,
    TradeSignal,
)


def _valid_positive(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and isfinite(float(value))
        and float(value) > 0
    )


def manage_position(position: PaperPosition | None, signal: TradeSignal, *, current_price: float):
    if not signal.valid or not _valid_positive(current_price):
        return PositionDecision(PositionAction.BLOCKED, "signal/data validation failed")
    if (
        isinstance(signal.confidence, bool)
        or not isinstance(signal.confidence, (int, float))
        or not isfinite(float(signal.confidence))
        or not 0 <= signal.confidence <= 1
    ):
        return PositionDecision(PositionAction.BLOCKED, "signal confidence invalid")

    if signal.direction is not None:
        if (
            not _valid_positive(signal.entry_price)
            or not _valid_positive(signal.stop_loss)
            or not _valid_positive(signal.take_profit)
        ):
            return PositionDecision(
                PositionAction.BLOCKED, "directional risk bracket missing or invalid"
            )
        if signal.direction == Direction.LONG:
            bracket_valid = signal.stop_loss < signal.entry_price < signal.take_profit
        elif signal.direction == Direction.SHORT:
            bracket_valid = signal.take_profit < signal.entry_price < signal.stop_loss
        else:
            bracket_valid = False
        if not bracket_valid:
            return PositionDecision(PositionAction.BLOCKED, "directional risk bracket inconsistent")

    if position is None:
        if signal.direction == Direction.LONG:
            return PositionDecision(PositionAction.OPEN_LONG, "validated LONG signal")
        if signal.direction == Direction.SHORT:
            return PositionDecision(PositionAction.OPEN_SHORT, "validated SHORT signal")
        return PositionDecision(PositionAction.NO_ACTION, "no directional entry")
    if position.direction == Direction.LONG:
        if current_price <= position.stop_loss:
            return PositionDecision(
                PositionAction.CLOSE_LONG, "LONG stop-loss touched", position.stop_loss
            )
        if current_price >= position.take_profit:
            return PositionDecision(
                PositionAction.CLOSE_LONG, "LONG take-profit touched", position.take_profit
            )
        if signal.direction == Direction.SHORT:
            return PositionDecision(
                PositionAction.REVERSE_TO_SHORT,
                "close LONG, then independently validate SHORT",
                current_price,
            )
        return PositionDecision(PositionAction.HOLD_LONG, "LONG remains within risk bracket")
    if position.direction == Direction.SHORT:
        if current_price >= position.stop_loss:
            return PositionDecision(
                PositionAction.CLOSE_SHORT, "SHORT stop-loss touched", position.stop_loss
            )
        if current_price <= position.take_profit:
            return PositionDecision(
                PositionAction.CLOSE_SHORT, "SHORT take-profit touched", position.take_profit
            )
        if signal.direction == Direction.LONG:
            return PositionDecision(
                PositionAction.REVERSE_TO_LONG,
                "close SHORT, then independently validate LONG",
                current_price,
            )
        return PositionDecision(PositionAction.HOLD_SHORT, "SHORT remains within risk bracket")
    return PositionDecision(PositionAction.BLOCKED, "existing position direction invalid")
