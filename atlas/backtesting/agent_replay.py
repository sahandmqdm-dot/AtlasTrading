from dataclasses import dataclass
from math import isfinite

from atlas.agents.base import SignalSide
from atlas.agents.orchestrator import decide
from atlas.agents.specialists import build_default_agents
from atlas.analysis.agent_performance import (
    AgentObservation,
    AgentPerformanceMatrix,
    build_agent_performance_matrix,
)
from atlas.analysis.consensus_independence import (
    ConsensusIndependenceReport,
    ConsensusStabilityReport,
    audit_consensus,
    audit_consensus_stability,
)
from atlas.analysis.engine import _build_context
from atlas.backtesting.engine import BacktestResult, BacktestTrade, _result, calculate_max_drawdown
from atlas.market_data.base import OHLCV
from atlas.trading.models import Direction, RiskParameters


@dataclass(frozen=True, slots=True)
class AgentReplayReport:
    backtest: BacktestResult
    total_candles: int
    evaluated_candles: int
    long_consensus: int
    short_consensus: int
    hold_or_veto: int
    specialists_count: int = 15
    performance_matrix: AgentPerformanceMatrix | None = None
    independence_report: ConsensusIndependenceReport | None = None
    stability_report: ConsensusStabilityReport | None = None
    performance_horizon_candles: int = 5
    scope: str = "OHLCV-only historical replay of deterministic 15-specialist logic"


def run_agent_replay(
    candles: list[OHLCV],
    *,
    parameters: RiskParameters | None = None,
    funding_rate_by_timestamp: dict[str, float] | None = None,
    start_index: int = 50,
    performance_horizon_candles: int = 5,
) -> AgentReplayReport:
    """Replay specialist consensus using candle-derived evidence; fill next open."""
    p = parameters or RiskParameters()
    p.validate()
    slippage_rate = float(p.slippage_rate)
    if (
        isinstance(performance_horizon_candles, bool)
        or not isinstance(performance_horizon_candles, int)
        or performance_horizon_candles < 1
    ):
        raise ValueError("performance_horizon_candles must be a positive integer")
    rows = sorted(candles, key=lambda x: x.timestamp)
    if len(rows) < 60 or start_index < 50 or start_index >= len(rows) - 1:
        raise ValueError("Insufficient candles or invalid replay start index")
    if len({c.timestamp for c in rows}) != len(rows):
        raise ValueError("Duplicate timestamps")
    if any(
        not all(isfinite(float(v)) and float(v) > 0 for v in (c.open, c.high, c.low, c.close))
        or c.high < max(c.open, c.close, c.low)
        or c.low > min(c.open, c.close, c.high)
        for c in rows
    ):
        raise ValueError("Invalid OHLC")
    rates = funding_rate_by_timestamp or {}
    if any(not isfinite(float(rate)) for rate in rates.values()):
        raise ValueError("Funding rates must be finite")

    trades = []
    position = None
    longs = shorts = holds = evaluated = 0
    agents = build_default_agents()
    pending_predictions: list[tuple[int, str, str, str]] = []
    observations: list[AgentObservation] = []
    independence_reports: list[ConsensusIndependenceReport] = []
    consensus_sides: list[str] = []
    for i in range(start_index, len(rows) - 1):
        # Finalize only predictions whose complete forward horizon is now known.
        for prediction_index, agent_name, predicted_side, regime in pending_predictions:
            if prediction_index + performance_horizon_candles == i:
                origin = rows[prediction_index]
                outcome = rows[i]
                if outcome.close > origin.close:
                    realized_side = "LONG"
                elif outcome.close < origin.close:
                    realized_side = "SHORT"
                else:
                    continue  # Flat outcomes are excluded, not scored as a win/loss.
                observations.append(
                    AgentObservation(
                        agent_name,
                        predicted_side,
                        realized_side,
                        regime,
                        outcome.timestamp.isoformat(),
                    )
                )
        pending_predictions = [
            item for item in pending_predictions if item[0] + performance_horizon_candles > i
        ]
        candle, nxt = rows[i], rows[i + 1]
        history = rows[max(0, i - 199) : i + 1]
        context = _build_context(history)
        context["risk_ok"] = context["atr_pct"] <= p.max_atr_pct
        context["max_atr_pct"] = p.max_atr_pct
        context["data_quality_allowed"] = True
        results = tuple(agent.analyze(context) for agent in agents)
        regime = str(context.get("regime_detail", context.get("regime", "unknown")))
        pending_predictions.extend(
            (i, result.agent, result.side.value, regime)
            for result in results
            if result.eligible
            and not result.veto
            and result.side in (SignalSide.LONG, SignalSide.SHORT)
        )
        consensus = decide(results)
        independence_reports.append(audit_consensus(results))
        consensus_sides.append(consensus.side.value if consensus.eligible else "HOLD")
        evaluated += 1
        if consensus.side == SignalSide.LONG and consensus.eligible:
            longs += 1
        elif consensus.side == SignalSide.SHORT and consensus.eligible:
            shorts += 1
        else:
            holds += 1

        if position:
            side, entry, qty, stop, target, entrytime, accrued = position
            rate = float(rates.get(candle.timestamp.isoformat(), 0.0))
            accrued += entry * qty * rate * (1 if side == Direction.LONG else -1)
            exit_price = reason = None
            if side == Direction.LONG:
                if candle.low <= stop:
                    exit_price, reason = float(stop) * (1.0 - slippage_rate), "STOP_LOSS"
                elif candle.high >= target:
                    exit_price, reason = float(target) * (1.0 - slippage_rate), "TAKE_PROFIT"
                elif consensus.side == SignalSide.SHORT and consensus.eligible:
                    exit_price = float(candle.close) * (1.0 - slippage_rate)
                    reason = "OPPOSITE_CONSENSUS"
            else:
                if candle.high >= stop:
                    exit_price, reason = float(stop) * (1.0 + slippage_rate), "STOP_LOSS"
                elif candle.low <= target:
                    exit_price, reason = float(target) * (1.0 + slippage_rate), "TAKE_PROFIT"
                elif consensus.side == SignalSide.LONG and consensus.eligible:
                    exit_price = float(candle.close) * (1.0 + slippage_rate)
                    reason = "OPPOSITE_CONSENSUS"
            if exit_price is not None:
                gross = (
                    (exit_price - entry) * qty
                    if side == Direction.LONG
                    else (entry - exit_price) * qty
                )
                fee = (entry + exit_price) * qty * p.fee_rate
                net = gross - fee - accrued
                trades.append(
                    BacktestTrade(
                        side,
                        entrytime,
                        candle.timestamp.isoformat(),
                        entry,
                        exit_price,
                        qty,
                        gross,
                        fee,
                        accrued,
                        net,
                        reason,
                    )
                )
                position = None
            else:
                position = (side, entry, qty, stop, target, entrytime, accrued)

        if (
            position is None
            and consensus.eligible
            and consensus.side in (SignalSide.LONG, SignalSide.SHORT)
        ):
            side = Direction.LONG if consensus.side == SignalSide.LONG else Direction.SHORT
            entry = float(nxt.open) * (
                1.0 + slippage_rate if side == Direction.LONG else 1.0 - slippage_rate
            )
            atr = float(context["atr_pct"]) / 100 * float(candle.close)
            stop_dist = atr * p.atr_multiple_stop
            target_dist = stop_dist * p.reward_risk_ratio
            stop = entry - stop_dist if side == Direction.LONG else entry + stop_dist
            target = entry + target_dist if side == Direction.LONG else entry - target_dist
            position = (
                side,
                entry,
                p.fixed_quote_notional / entry,
                stop,
                target,
                nxt.timestamp.isoformat(),
                0.0,
            )

    if position:
        side, entry, qty, stop, target, entrytime, accrued = position
        last = rows[-1]
        accrued += (
            entry
            * qty
            * float(rates.get(last.timestamp.isoformat(), 0.0))
            * (1 if side == Direction.LONG else -1)
        )
        exit_price = float(last.close) * (
            1.0 - slippage_rate if side == Direction.LONG else 1.0 + slippage_rate
        )
        gross = (exit_price - entry) * qty if side == Direction.LONG else (entry - exit_price) * qty
        fee = (entry + exit_price) * qty * p.fee_rate
        trades.append(
            BacktestTrade(
                side,
                entrytime,
                last.timestamp.isoformat(),
                entry,
                exit_price,
                qty,
                gross,
                fee,
                accrued,
                gross - fee - accrued,
                "END_OF_DATA",
            )
        )
    # Score any remaining predictions whose horizon closes on the final candle.
    for prediction_index, agent_name, predicted_side, regime in pending_predictions:
        outcome_index = prediction_index + performance_horizon_candles
        if outcome_index >= len(rows):
            continue
        origin, outcome = rows[prediction_index], rows[outcome_index]
        if outcome.close == origin.close:
            continue
        realized_side = "LONG" if outcome.close > origin.close else "SHORT"
        observations.append(
            AgentObservation(
                agent_name,
                predicted_side,
                realized_side,
                regime,
                outcome.timestamp.isoformat(),
            )
        )
    matrix = build_agent_performance_matrix(observations)
    dd = calculate_max_drawdown(trades, p.fixed_quote_notional)
    return AgentReplayReport(
        _result(trades, dd),
        len(rows),
        evaluated,
        longs,
        shorts,
        holds,
        performance_matrix=matrix,
        independence_report=independence_reports[-1] if independence_reports else None,
        stability_report=audit_consensus_stability(consensus_sides),
        performance_horizon_candles=performance_horizon_candles,
    )
