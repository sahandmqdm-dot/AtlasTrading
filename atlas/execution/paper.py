"""Paper-only order simulator; deliberately has no exchange order client."""

from collections.abc import Mapping, Sequence
import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite

from atlas.trading.futures_risk import FuturesRiskReport
from atlas.trading.kill_switch import PersistentKillSwitch
from atlas.trading.ledger import PaperLedger
from atlas.trading.models import Direction, PositionAction, TradeSignal
from atlas.trading.portfolio_risk import PaperExposure, assess_paper_portfolio
from atlas.trading.positions import manage_position


def _paper_signal_id(signal: TradeSignal) -> str:
    """Stable per-candle directional id; explicit upstream IDs are authoritative."""
    if signal.signal_id is not None:
        return signal.signal_id.strip()
    direction = signal.direction.value if signal.direction is not None else "NONE"
    identity = "|".join((signal.symbol.strip().upper(), signal.timeframe.strip(),
                         signal.timestamp.astimezone(UTC).isoformat(), direction))
    return "auto:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _positive_value(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and isfinite(float(value))
        and float(value) > 0
    )


@dataclass(frozen=True, slots=True)
class PaperExecution:
    action: PositionAction
    reason: str
    opened_position_id: int | None = None
    closed_trade_id: int | None = None
    fill_price: float | None = None


class PaperTradingEngine:
    def __init__(
        self,
        ledger: PaperLedger,
        kill_switch: PersistentKillSwitch | None = None,
    ):
        self.ledger = ledger
        self.kill_switch = kill_switch or PersistentKillSwitch()

    def process_futures(
        self,
        signal: TradeSignal,
        *,
        current_price: float,
        mark_price: float,
        risk_report: FuturesRiskReport,
        returns_by_symbol: Mapping[str, Sequence[float]] | None = None,
    ) -> PaperExecution:
        """Paper entry path that requires a fresh, allowed futures-risk assessment."""
        if self.kill_switch.is_tripped():
            return PaperExecution(
                PositionAction.BLOCKED, "kill switch is tripped; paper entries paused"
            )
        if not isinstance(risk_report, FuturesRiskReport) or not risk_report.allowed:
            return PaperExecution(PositionAction.BLOCKED, "futures risk gate missing or rejected")
        if (
            not isinstance(risk_report.symbol, str)
            or risk_report.symbol.strip().upper() != signal.symbol.strip().upper()
        ):
            return PaperExecution(PositionAction.BLOCKED, "futures risk symbol mismatch")
        if (
            isinstance(mark_price, bool)
            or not isinstance(mark_price, (int, float))
            or not isfinite(float(mark_price))
            or mark_price <= 0
            or risk_report.mark_price is None
            or not isfinite(float(risk_report.mark_price))
            or abs(float(mark_price) - float(risk_report.mark_price))
            > max(1e-9, abs(float(mark_price)) * 1e-8)
        ):
            return PaperExecution(PositionAction.BLOCKED, "futures mark-price snapshot mismatch")
        if risk_report.status not in {"NORMAL", "WARNING"}:
            return PaperExecution(PositionAction.BLOCKED, "futures risk status is not entry-safe")
        if risk_report.direction != signal.direction:
            return PaperExecution(PositionAction.BLOCKED, "futures risk direction mismatch")
        if (
            not isinstance(risk_report.mark_price_source, str)
            or not risk_report.mark_price_source.strip()
            or not isinstance(risk_report.mark_fetched_at, datetime)
            or risk_report.mark_fetched_at.tzinfo is None
            or risk_report.mark_fetched_at.utcoffset() is None
            or isinstance(risk_report.max_mark_age_seconds, bool)
            or not isinstance(risk_report.max_mark_age_seconds, int)
            or risk_report.max_mark_age_seconds <= 0
        ):
            return PaperExecution(PositionAction.BLOCKED, "futures mark-price provenance missing")
        mark_age = (datetime.now(UTC) - risk_report.mark_fetched_at).total_seconds()
        if mark_age < -5 or mark_age > risk_report.max_mark_age_seconds:
            return PaperExecution(
                PositionAction.BLOCKED, "futures mark-price snapshot is stale or future-dated"
            )
        return self.process(
            signal,
            current_price=current_price,
            returns_by_symbol=returns_by_symbol,
        )

    def monitor_position(
        self,
        symbol: str,
        *,
        mark_price: float,
        mark_fetched_at,
        candle_open: float | None = None,
        candle_high: float | None = None,
        candle_low: float | None = None,
        candle_timestamp=None,
        max_mark_age_seconds: int = 30,
    ) -> PaperExecution:
        """Evaluate paper stops/targets using a fresh mark and conservative OHLC ordering.

        Only candles strictly after the position open time contribute high/low touches.
        If both stop and target are touched in one candle, stop-loss is assumed first.
        This method never opens or reverses a position.
        """
        position = self.ledger.get_open_position(symbol)
        if position is None:
            return PaperExecution(PositionAction.NO_ACTION, "no open paper position")
        if (
            isinstance(mark_price, bool)
            or not isinstance(mark_price, (int, float))
            or not isfinite(float(mark_price))
            or float(mark_price) <= 0
            or not isinstance(mark_fetched_at, datetime)
            or mark_fetched_at.tzinfo is None
            or mark_fetched_at.utcoffset() is None
            or isinstance(max_mark_age_seconds, bool)
            or not isinstance(max_mark_age_seconds, int)
            or max_mark_age_seconds <= 0
        ):
            return PaperExecution(PositionAction.BLOCKED, "invalid paper mark-price evidence")
        age = (datetime.now(UTC) - mark_fetched_at).total_seconds()
        if age < -5 or age > max_mark_age_seconds:
            return PaperExecution(
                PositionAction.BLOCKED, "paper mark-price evidence is stale or future-dated"
            )
        mark = float(mark_price)
        use_candle_range = (
            isinstance(candle_timestamp, datetime)
            and candle_timestamp.tzinfo is not None
            and candle_timestamp.utcoffset() is not None
            and candle_timestamp > position.opened_at
            and _positive_value(candle_high)
            and _positive_value(candle_low)
            and candle_high >= candle_low
            and (candle_open is None or (
                _positive_value(candle_open) and candle_low <= candle_open <= candle_high
            ))
        )
        high = float(candle_high) if use_candle_range else mark
        low = float(candle_low) if use_candle_range else mark
        if position.direction == Direction.LONG:
            stop_hit = mark <= position.stop_loss or low <= position.stop_loss
            target_hit = mark >= position.take_profit or high >= position.take_profit
            if stop_hit:
                # If a bar opens through the stop, do not pretend to fill at the
                # stop price. Use the worse of mark and bar open as the reference.
                reference = min(mark, position.stop_loss)
                if use_candle_range and candle_open is not None and float(candle_open) < position.stop_loss:
                    reference = min(reference, float(candle_open))
                action, reason = PositionAction.CLOSE_LONG, "paper LONG stop-loss touched"
            elif target_hit:
                reference = position.take_profit
                action, reason = PositionAction.CLOSE_LONG, "paper LONG take-profit touched"
            else:
                return PaperExecution(PositionAction.HOLD_LONG, "paper LONG remains within bracket")
            fill = reference * (1 - self.ledger.parameters.slippage_rate)
        else:
            stop_hit = mark >= position.stop_loss or high >= position.stop_loss
            target_hit = mark <= position.take_profit or low <= position.take_profit
            if stop_hit:
                # Gap-up through a short stop is adverse; price the exit at the
                # worse open/mark, not the stop trigger level.
                reference = max(mark, position.stop_loss)
                if use_candle_range and candle_open is not None and float(candle_open) > position.stop_loss:
                    reference = max(reference, float(candle_open))
                action, reason = PositionAction.CLOSE_SHORT, "paper SHORT stop-loss touched"
            elif target_hit:
                reference = position.take_profit
                action, reason = PositionAction.CLOSE_SHORT, "paper SHORT take-profit touched"
            else:
                return PaperExecution(
                    PositionAction.HOLD_SHORT, "paper SHORT remains within bracket"
                )
            fill = reference * (1 + self.ledger.parameters.slippage_rate)
        closed = self.ledger.close_position(symbol, exit_price=fill)
        return PaperExecution(action, reason, closed_trade_id=int(closed["id"]), fill_price=fill)

    def process(
        self,
        signal: TradeSignal,
        *,
        current_price: float,
        returns_by_symbol: Mapping[str, Sequence[float]] | None = None,
    ) -> PaperExecution:
        durable_signal_id = _paper_signal_id(signal)
        previously_processed = self.ledger.position_by_signal_id(durable_signal_id)
        if previously_processed is not None:
            return PaperExecution(
                PositionAction.BLOCKED,
                "duplicate paper signal already recorded; no second entry permitted",
                opened_position_id=(int(previously_processed["id"])
                                    if previously_processed["status"] == "OPEN" else None),
                closed_trade_id=(int(previously_processed["id"])
                                 if previously_processed["status"] == "CLOSED" else None),
            )
        position = self.ledger.get_open_position(signal.symbol)
        decision = manage_position(position, signal, current_price=current_price)
        action = decision.action
        if self.kill_switch.is_tripped() and action in (
            PositionAction.OPEN_LONG,
            PositionAction.OPEN_SHORT,
            PositionAction.REVERSE_LONG,
            PositionAction.REVERSE_SHORT,
        ):
            return PaperExecution(
                PositionAction.BLOCKED, "kill switch is tripped; paper entries paused"
            )
        if action in (
            PositionAction.BLOCKED,
            PositionAction.NO_ACTION,
            PositionAction.HOLD_LONG,
            PositionAction.HOLD_SHORT,
        ):
            return PaperExecution(action, decision.reason)

        close_action = action in (
            PositionAction.CLOSE_LONG,
            PositionAction.CLOSE_SHORT,
            PositionAction.REVERSE_TO_LONG,
            PositionAction.REVERSE_TO_SHORT,
        )
        opens_position = action in (
            PositionAction.OPEN_LONG,
            PositionAction.OPEN_SHORT,
            PositionAction.REVERSE_TO_LONG,
            PositionAction.REVERSE_TO_SHORT,
        )
        if opens_position:
            direction = (
                Direction.LONG
                if action in (PositionAction.OPEN_LONG, PositionAction.REVERSE_TO_LONG)
                else Direction.SHORT
            )
            if signal.direction != direction:
                return PaperExecution(PositionAction.BLOCKED, "directional signal mismatch")
            exposures = [
                PaperExposure(
                    item.symbol,
                    item.direction.value,
                    item.quantity * item.entry_price,
                )
                for item in self.ledger.open_positions()
                if item.symbol != signal.symbol
            ]
            exposures.append(
                PaperExposure(
                    signal.symbol,
                    direction.value,
                    self.ledger.parameters.fixed_quote_notional,
                )
            )
            portfolio = assess_paper_portfolio(exposures, returns_by_symbol or {})
            if not portfolio.allowed:
                return PaperExecution(
                    PositionAction.BLOCKED,
                    "paper portfolio risk veto: " + "; ".join(portfolio.reasons),
                )

        # Reversals are one ledger transaction: the old close and new open either
        # both commit or both roll back, so a failed opening cannot strand us flat.
        if action in (PositionAction.REVERSE_TO_LONG, PositionAction.REVERSE_TO_SHORT):
            direction = (
                Direction.LONG if action == PositionAction.REVERSE_TO_LONG else Direction.SHORT
            )
            if (
                position is None
                or signal.direction != direction
                or signal.stop_loss is None
                or signal.take_profit is None
                or not isfinite(float(signal.entry_price))
                or signal.entry_price <= 0
            ):
                return PaperExecution(PositionAction.BLOCKED, "reversal signal or bracket invalid")
            stop_distance = abs(signal.entry_price - signal.stop_loss)
            target_distance = abs(signal.take_profit - signal.entry_price)
            slip = self.ledger.parameters.slippage_rate
            close_fill = current_price * (
                1 - slip if position.direction == Direction.LONG else 1 + slip
            )
            open_fill = current_price * (1 + slip if direction == Direction.LONG else 1 - slip)
            stop = (
                open_fill - stop_distance
                if direction == Direction.LONG
                else open_fill + stop_distance
            )
            target = (
                open_fill + target_distance
                if direction == Direction.LONG
                else open_fill - target_distance
            )
            try:
                with self.kill_switch.entry_guard() as safety_state:
                    if safety_state.tripped:
                        return PaperExecution(
                            PositionAction.BLOCKED,
                            "kill switch is tripped; paper reversal entry paused",
                        )
                    closed, opened = self.ledger.reverse_position(
                        signal.symbol,
                        exit_price=close_fill,
                        timeframe=signal.timeframe,
                        direction=direction,
                        entry_price=open_fill,
                        stop_loss=stop,
                        take_profit=target,
                        timestamp=signal.timestamp,
                        signal_id=durable_signal_id,
                    )
            except sqlite3.IntegrityError:
                return PaperExecution(PositionAction.BLOCKED, "duplicate paper signal or ledger uniqueness conflict")
            except RuntimeError:
                return PaperExecution(
                    PositionAction.BLOCKED, "kill-switch lock unavailable; paper reversal blocked"
                )
            return PaperExecution(
                action,
                decision.reason,
                opened_position_id=opened.position_id,
                closed_trade_id=int(closed["id"]),
                fill_price=open_fill,
            )

        closed_id = None
        if close_action:
            if position is None:
                return PaperExecution(PositionAction.BLOCKED, "position disappeared before close")
            slip = self.ledger.parameters.slippage_rate
            close_fill = current_price * (
                1 - slip if position.direction == Direction.LONG else 1 + slip
            )
            closed = self.ledger.close_position(
                signal.symbol, exit_price=close_fill, timestamp=signal.timestamp
            )
            closed_id = int(closed["id"])
            if action in (PositionAction.CLOSE_LONG, PositionAction.CLOSE_SHORT):
                return PaperExecution(
                    action, decision.reason, closed_trade_id=closed_id, fill_price=close_fill
                )

        if action in (
            PositionAction.OPEN_LONG,
            PositionAction.OPEN_SHORT,
            PositionAction.REVERSE_TO_LONG,
            PositionAction.REVERSE_TO_SHORT,
        ):
            direction = (
                Direction.LONG
                if action in (PositionAction.OPEN_LONG, PositionAction.REVERSE_TO_LONG)
                else Direction.SHORT
            )
            if (
                signal.direction != direction
                or signal.stop_loss is None
                or signal.take_profit is None
            ):
                return PaperExecution(
                    PositionAction.BLOCKED,
                    "directional signal or risk bracket missing",
                    closed_trade_id=closed_id,
                )
            slip = self.ledger.parameters.slippage_rate
            fill = current_price * (1 + slip if direction == Direction.LONG else 1 - slip)
            stop_distance = abs(signal.entry_price - signal.stop_loss)
            target_distance = abs(signal.take_profit - signal.entry_price)
            stop = fill - stop_distance if direction == Direction.LONG else fill + stop_distance
            target = (
                fill + target_distance if direction == Direction.LONG else fill - target_distance
            )
            try:
                with self.kill_switch.entry_guard() as safety_state:
                    if safety_state.tripped:
                        return PaperExecution(
                            PositionAction.BLOCKED, "kill switch is tripped; paper entries paused"
                        )
                    opened = self.ledger.open_position(
                        symbol=signal.symbol,
                        timeframe=signal.timeframe,
                        direction=direction,
                        price=fill,
                        stop_loss=stop,
                        take_profit=target,
                        timestamp=signal.timestamp,
                        signal_id=durable_signal_id,
                    )
            except sqlite3.IntegrityError:
                return PaperExecution(PositionAction.BLOCKED, "duplicate paper signal or ledger uniqueness conflict")
            except RuntimeError:
                return PaperExecution(
                    PositionAction.BLOCKED, "kill-switch lock unavailable; paper entry blocked"
                )
            return PaperExecution(
                action,
                decision.reason,
                opened_position_id=opened.position_id,
                closed_trade_id=closed_id,
                fill_price=fill,
            )
        return PaperExecution(action, decision.reason, closed_trade_id=closed_id)
