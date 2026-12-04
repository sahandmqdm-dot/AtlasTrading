from dataclasses import dataclass, replace, asdict
from datetime import datetime
from math import isfinite

from atlas.market_data.base import OHLCV
from atlas.trading.models import Direction, RiskParameters
from atlas.trading.signals import generate_signal
from atlas.research.experiment_integrity import ExperimentIdentity


@dataclass(frozen=True, slots=True)
class BacktestTrade:
    direction: Direction
    entry_time: str
    exit_time: str
    entry_price: float
    exit_price: float
    quantity: float
    gross_pnl: float
    fees: float
    funding: float
    net_pnl: float
    exit_reason: str


@dataclass(frozen=True, slots=True)
class EquityPoint:
    timestamp: str
    equity: float
    realized_pnl: float
    unrealized_pnl: float
    fees: float
    funding: float
    peak_equity: float
    drawdown_pct: float


@dataclass(frozen=True, slots=True)
class BacktestResult:
    trades: tuple[BacktestTrade, ...]
    net_pnl: float
    gross_pnl: float
    fees: float
    funding: float
    win_rate: float
    profit_factor: float
    max_drawdown_pct: float
    trade_count: int
    equity_curve: tuple[EquityPoint, ...] = ()
    experiment_fingerprint: str | None = None

    @property
    def sharpe_ratio(self) -> float:
        """Per-trade Sharpe (not annualized; candle-frequency metadata is not enough)."""
        from statistics import mean, pstdev

        returns = [
            trade.net_pnl / (trade.entry_price * trade.quantity)
            for trade in self.trades
            if trade.entry_price > 0 and trade.quantity > 0
        ]
        deviation = pstdev(returns) if len(returns) > 1 else 0.0
        return mean(returns) / deviation if deviation > 0 else 0.0


def _normalize_funding_events(rates: dict[str, float] | None):
    """Parse funding settlements into sorted, timezone-aware event timestamps."""
    events = []
    for raw_timestamp, rate in (rates or {}).items():
        timestamp = datetime.fromisoformat(raw_timestamp)
        if timestamp.tzinfo is None:
            raise ValueError("Funding event timestamps must be timezone-aware")
        if not isfinite(float(rate)):
            raise ValueError("Funding rates must be finite")
        events.append((timestamp, float(rate)))
    events.sort(key=lambda item: item[0])
    if len({timestamp for timestamp, _ in events}) != len(events):
        raise ValueError("Duplicate funding event timestamps")
    return events


def calculate_max_drawdown(trades, starting_equity: float) -> float:
    """Compute drawdown from a positive virtual-paper equity baseline."""
    if not isfinite(starting_equity) or starting_equity <= 0:
        raise ValueError("starting_equity must be finite and positive")
    equity = peak = float(starting_equity)
    max_drawdown = 0.0
    for trade in trades:
        equity += float(trade.net_pnl)
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, (peak - equity) / peak * 100 if peak > 0 else 100.0)
    return max_drawdown


def _equity_point(timestamp, equity, realized, unrealized, fees, funding, peak):
    peak = max(peak, equity)
    drawdown = (peak - equity) / peak * 100 if peak > 0 else 100.0
    return EquityPoint(
        timestamp.isoformat(),
        float(equity),
        float(realized),
        float(unrealized),
        float(fees),
        float(funding),
        float(peak),
        float(drawdown),
    )


def _result(trades, max_dd=0.0, equity_curve=()):
    gross = sum(t.gross_pnl for t in trades)
    fees = sum(t.fees for t in trades)
    funding = sum(t.funding for t in trades)
    net = sum(t.net_pnl for t in trades)
    wins = sum(t.net_pnl > 0 for t in trades)
    gains = sum(t.net_pnl for t in trades if t.net_pnl > 0)
    losses = abs(sum(t.net_pnl for t in trades if t.net_pnl < 0))
    return BacktestResult(
        tuple(trades),
        net,
        gross,
        fees,
        funding,
        wins / len(trades) if trades else 0.0,
        gains / losses if losses else (float("inf") if gains else 0.0),
        max_dd,
        len(trades),
        tuple(equity_curve),
    )


def run_backtest(
    candles: list[OHLCV],
    *,
    parameters: RiskParameters | None = None,
    funding_rate_by_timestamp: dict[str, float] | None = None,
    start_index: int = 50,
    experiment_identity: ExperimentIdentity | None = None,
    experiment_registry=None,
):
    p = parameters or RiskParameters()
    p.validate()
    if experiment_identity is not None and not isinstance(experiment_identity, ExperimentIdentity):
        raise TypeError("experiment_identity must be an ExperimentIdentity")
    if experiment_registry is not None:
        from atlas.research.experiment_registry import ExperimentRegistry
        if not isinstance(experiment_registry, ExperimentRegistry):
            raise TypeError("experiment_registry must be an ExperimentRegistry")
        if experiment_identity is None:
            raise ValueError("experiment_identity is required when experiment_registry is supplied")
    if experiment_identity is not None:
        declared_risk = experiment_identity.parameters.get("risk_parameters")
        if declared_risk is not None and declared_risk != asdict(p):
            raise ValueError("Experiment risk_parameters do not match the backtest RiskParameters")
    if experiment_registry is not None:
        experiment_registry.register(experiment_identity)
    rows = sorted(candles, key=lambda c: c.timestamp)
    if len(rows) < 55 or start_index < 50 or start_index >= len(rows) - 1:
        raise ValueError("Insufficient candles or invalid test start index")
    if len({c.timestamp for c in rows}) != len(rows):
        raise ValueError("Duplicate timestamps")
    if any(
        not all(isfinite(float(v)) and float(v) > 0 for v in (c.open, c.high, c.low, c.close))
        or float(c.high) < max(float(c.open), float(c.close), float(c.low))
        or float(c.low) > min(float(c.open), float(c.close), float(c.high))
        for c in rows
    ):
        raise ValueError("Invalid OHLC")
    funding_events = _normalize_funding_events(funding_rate_by_timestamp)
    trades = []
    pos = None
    equity = peak = p.fixed_quote_notional
    maxdd = 0.0
    equity_curve = []
    realized_pnl = 0.0
    cumulative_fees = 0.0
    cumulative_funding = 0.0
    for i in range(start_index, len(rows) - 1):
        c, nxt = rows[i], rows[i + 1]
        opened_this_candle = False
        hist = rows[max(0, i - 199) : i + 1]
        sig = generate_signal(hist, parameters=p)
        if pos:
            side, entry, qty, stop, target, entrytime, funding_accrued, funding_cursor = pos
            entry_dt = datetime.fromisoformat(entrytime)
            funding_accrued += sum(
                entry * qty * rate * (1 if side == Direction.LONG else -1)
                for event_dt, rate in funding_events
                if funding_cursor < event_dt <= c.timestamp and event_dt > entry_dt
            )
            pos = (side, entry, qty, stop, target, entrytime, funding_accrued, c.timestamp)
            exitp = reason = None
            if side == Direction.LONG:
                if float(c.low) <= stop:
                    # Stop gap-through: fill from bar open if already below stop.
                    reference = min(float(c.open), stop)
                    exitp, reason = reference * (1 - p.slippage_rate), "STOP_LOSS"
                elif float(c.high) >= target:
                    # Favorable target gap: use open rather than stale target price.
                    reference = max(float(c.open), target)
                    exitp, reason = reference * (1 - p.slippage_rate), "TAKE_PROFIT"
                elif sig.direction == Direction.SHORT:
                    exitp, reason = float(c.close) * (1 - p.slippage_rate), "OPPOSITE_SIGNAL"
            else:
                if float(c.high) >= stop:
                    # Stop gap-through: fill from bar open if already above stop.
                    reference = max(float(c.open), stop)
                    exitp, reason = reference * (1 + p.slippage_rate), "STOP_LOSS"
                elif float(c.low) <= target:
                    # Favorable target gap: use open rather than stale target price.
                    reference = min(float(c.open), target)
                    exitp, reason = reference * (1 + p.slippage_rate), "TAKE_PROFIT"
                elif sig.direction == Direction.LONG:
                    exitp, reason = float(c.close) * (1 + p.slippage_rate), "OPPOSITE_SIGNAL"
            if exitp is not None:
                gross = (exitp - entry) * qty if side == Direction.LONG else (entry - exitp) * qty
                fee = (entry + exitp) * qty * p.fee_rate
                fund = funding_accrued
                net = gross - fee - fund
                trades.append(
                    BacktestTrade(
                        side,
                        entrytime,
                        c.timestamp.isoformat(),
                        entry,
                        exitp,
                        qty,
                        gross,
                        fee,
                        fund,
                        net,
                        reason,
                    )
                )
                equity += net
                realized_pnl += net
                cumulative_fees += fee
                cumulative_funding += fund
                peak = max(peak, equity)
                maxdd = max(maxdd, (peak - equity) / peak * 100 if peak > 0 else 100.0)
                pos = None
        if pos is None and sig.direction:
            # Signal from candle i, simulated fill at candle i+1 open: no same-bar look-ahead.
            entry = float(nxt.open) * (
                1 + p.slippage_rate if sig.direction == Direction.LONG else 1 - p.slippage_rate
            )
            if sig.stop_loss and sig.take_profit:
                stop_distance = abs(sig.entry_price - sig.stop_loss)
                target_distance = abs(sig.take_profit - sig.entry_price)
                stop = (
                    entry - stop_distance
                    if sig.direction == Direction.LONG
                    else entry + stop_distance
                )
                target = (
                    entry + target_distance
                    if sig.direction == Direction.LONG
                    else entry - target_distance
                )
                pos = (
                    sig.direction,
                    entry,
                    p.fixed_quote_notional / entry,
                    stop,
                    target,
                    nxt.timestamp.isoformat(),
                    0.0,
                    nxt.timestamp,
                )
                opened_this_candle = True
        # Mark to the current candle close. Open positions include estimated exit
        # costs and paid entry fees; OHLC ordering is not inferred here.
        if pos and not opened_this_candle:
            side, entry, qty, _, _, entrytime, fund, _ = pos
            mark = float(c.close)
            unrealized = (mark - entry) * qty if side == Direction.LONG else (entry - mark) * qty
            entry_fee = entry * qty * p.fee_rate
            estimated_exit_fee = mark * qty * p.fee_rate
            equity_snapshot = (
                p.fixed_quote_notional
                + realized_pnl
                + unrealized
                - fund
                - entry_fee
                - estimated_exit_fee
            )
            snapshot_fees = cumulative_fees + entry_fee + estimated_exit_fee
            snapshot_funding = cumulative_funding + fund
        else:
            unrealized = 0.0
            equity_snapshot = p.fixed_quote_notional + realized_pnl
            snapshot_fees = cumulative_fees
            snapshot_funding = cumulative_funding
        peak = max(peak, equity_snapshot)
        maxdd = max(maxdd, (peak - equity_snapshot) / peak * 100 if peak > 0 else 100.0)
        equity_curve.append(
            _equity_point(
                c.timestamp,
                equity_snapshot,
                realized_pnl,
                unrealized,
                snapshot_fees,
                snapshot_funding,
                peak,
            )
        )
    if pos:
        side, entry, qty, _, _, entrytime, funding_accrued, funding_cursor = pos
        last = rows[-1]
        entry_dt = datetime.fromisoformat(entrytime)
        funding_accrued += sum(
            entry * qty * rate * (1 if side == Direction.LONG else -1)
            for event_dt, rate in funding_events
            if funding_cursor < event_dt <= last.timestamp and event_dt > entry_dt
        )
        exitp = float(last.close) * (
            1 - p.slippage_rate if side == Direction.LONG else 1 + p.slippage_rate
        )
        gross = (exitp - entry) * qty if side == Direction.LONG else (entry - exitp) * qty
        fee = (entry + exitp) * qty * p.fee_rate
        end_net = gross - fee - funding_accrued
        trades.append(
            BacktestTrade(
                side,
                entrytime,
                last.timestamp.isoformat(),
                entry,
                exitp,
                qty,
                gross,
                fee,
                funding_accrued,
                end_net,
                "END_OF_DATA",
            )
        )
        equity += end_net
        realized_pnl += end_net
        cumulative_fees += fee
        cumulative_funding += funding_accrued
        peak = max(peak, equity)
        maxdd = max(maxdd, (peak - equity) / peak * 100 if peak > 0 else 100.0)
        equity_curve.append(
            _equity_point(
                last.timestamp, equity, realized_pnl, 0.0, cumulative_fees, cumulative_funding, peak
            )
        )
    result = _result(trades, maxdd, equity_curve)
    if experiment_identity is not None:
        result = replace(result, experiment_fingerprint=experiment_identity.fingerprint)
    if experiment_registry is not None:
        experiment_registry.complete(experiment_identity.fingerprint, {
            "trade_count": result.trade_count, "net_pnl": result.net_pnl,
            "gross_pnl": result.gross_pnl, "fees": result.fees,
            "funding": result.funding, "win_rate": result.win_rate,
            "profit_factor": result.profit_factor if isfinite(result.profit_factor) else None,
            "profit_factor_unbounded": not isfinite(result.profit_factor),
            "max_drawdown_pct": result.max_drawdown_pct,
        })
    return result
