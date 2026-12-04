from dataclasses import dataclass
from bisect import bisect_right
from datetime import datetime
from math import isfinite

from atlas.agents.base import SignalSide
from atlas.agents.orchestrator import decide
from atlas.agents.specialists import build_default_agents
from atlas.analysis.performance_drift import AgentDriftSnapshot, detect_performance_drift
from atlas.analysis.agent_performance import (
    AgentObservation,
    AgentPerformanceMatrix,
    build_agent_performance_matrix,
)
from atlas.analysis.agent_regime_reliability import (
    AgentRegimeReliabilityMatrix,
    build_agent_regime_reliability_matrix,
)
from atlas.analysis.regime_adaptive_intelligence import canonical_regime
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
class AgentReplayCoverage:
    agent: str
    regime: str
    evaluated: int
    directional_predictions: int
    holds: int
    vetoes: int
    ineligible: int
    directional_coverage: float
    veto_rate: float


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
    performance_drift: tuple[AgentDriftSnapshot, ...] = ()
    regime_reliability: AgentRegimeReliabilityMatrix | None = None
    coverage_rows: tuple[AgentReplayCoverage, ...] = ()
    scope: str = "OHLCV plus exact-timestamp funding fixed-notional historical replay of deterministic 15-specialist logic"
    execution_cost_status: str = "ESTIMATED_ONLY"
    execution_cost_source: str | None = None
    observed_execution_quotes: int = 0
    missing_execution_quote_timestamps: tuple[str, ...] = ()
    execution_cost_promotion_eligible: bool = False
    fee_model_status: str = "CONFIGURED_RATE_ASSUMPTION"
    fee_rate_assumption: float = 0.0005
    execution_quote_max_age_seconds: float = 60.0
    l2_execution_cost_status: str = "NOT_REQUESTED"
    observed_l2_execution_quotes: int = 0
    missing_l2_execution_quote_timestamps: tuple[str, ...] = ()
    estimated_l2_market_impact_bps: float | None = None
    account_drawdown_valid: bool = False
    drawdown_basis: str = (
        "fixed_quote_notional baseline; no account-capital constraint or bankruptcy stop; "
        "not a valid account-equity drawdown"
    )


def run_agent_replay(
    candles: list[OHLCV],
    *,
    parameters: RiskParameters | None = None,
    funding_rate_by_timestamp: dict[str, float] | None = None,
    start_index: int = 50,
    performance_horizon_candles: int = 5,
    order_book_snapshots: list[dict] | None = None,
    execution_source: str | None = None,
    require_observed_execution_costs: bool = False,
    execution_quote_max_age_seconds: float = 60.0,
    order_book_l2_snapshots: list[dict] | None = None,
    require_l2_execution_costs: bool = False,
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
    if require_observed_execution_costs and not execution_source:
        raise ValueError("execution_source is required when observed execution costs are mandatory")
    if not isfinite(float(execution_quote_max_age_seconds)) or execution_quote_max_age_seconds <= 0:
        raise ValueError("execution_quote_max_age_seconds must be finite and positive")
    quote_by_timestamp = {}
    for quote in order_book_snapshots or []:
        stamp = quote.get("timestamp")
        if stamp is None or stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("Execution quote timestamps must be timezone-aware")
        source = str(quote.get("source", "")).strip().lower()
        if execution_source and source != execution_source.strip().lower():
            continue
        key = stamp.isoformat()
        if key in quote_by_timestamp:
            raise ValueError("Duplicate execution quote timestamp for selected source")
        bid, ask = float(quote["best_bid"]), float(quote["best_ask"])
        bid_size, ask_size = float(quote["bid_size"]), float(quote["ask_size"])
        if not all(isfinite(x) and x > 0 for x in (bid, ask, bid_size, ask_size)) or bid >= ask:
            raise ValueError("Invalid execution quote")
        quote_by_timestamp[key] = {"bid": bid, "ask": ask, "bid_size": bid_size, "ask_size": ask_size, "source": source}
    ordered_quotes = sorted(quote_by_timestamp.items(), key=lambda item: datetime.fromisoformat(item[0]))
    quote_times = [datetime.fromisoformat(item[0]) for item in ordered_quotes]
    l2_by_timestamp = {}
    for snapshot in order_book_l2_snapshots or []:
        stamp = snapshot.get("timestamp")
        source = str(snapshot.get("source", "")).strip().lower()
        if stamp is None or stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("L2 execution timestamps must be timezone-aware")
        if execution_source and source != execution_source.strip().lower():
            continue
        key = stamp.isoformat()
        if key in l2_by_timestamp:
            raise ValueError("Duplicate L2 execution timestamp for selected source")
        normalized = {}
        for side in ("bids", "asks"):
            levels = snapshot.get(side)
            if not isinstance(levels, (list, tuple)) or not levels:
                raise ValueError("L2 execution snapshot requires non-empty bids and asks")
            parsed = [(float(x[0]), float(x[1])) for x in levels]
            if any(not isfinite(price) or not isfinite(size) or price <= 0 or size <= 0 for price, size in parsed):
                raise ValueError("L2 execution levels must be finite and positive")
            prices = [x[0] for x in parsed]
            if len(set(prices)) != len(prices):
                raise ValueError("Duplicate L2 execution price")
            if side == "bids" and any(a <= b for a, b in zip(prices, prices[1:])):
                raise ValueError("L2 bids must be descending")
            if side == "asks" and any(a >= b for a, b in zip(prices, prices[1:])):
                raise ValueError("L2 asks must be ascending")
            normalized[side] = parsed
        if normalized["bids"][0][0] >= normalized["asks"][0][0]:
            raise ValueError("Crossed L2 execution book")
        l2_by_timestamp[key] = normalized
    ordered_l2 = sorted(l2_by_timestamp.items(), key=lambda item: datetime.fromisoformat(item[0]))
    l2_times = [datetime.fromisoformat(item[0]) for item in ordered_l2]
    observed_quote_timestamps = set()
    missing_quote_timestamps = set()
    observed_l2_timestamps = set()
    missing_l2_timestamps = set()
    l2_impact_bps = []

    def execution_fill(timestamp, direction, quantity, *, is_entry, fallback_price):
        key = timestamp.isoformat()
        quote_index = bisect_right(quote_times, timestamp) - 1
        if quote_index < 0:
            missing_quote_timestamps.add(key)
            if require_l2_execution_costs:
                missing_l2_timestamps.add(key)
            return fallback_price
        quote_stamp = quote_times[quote_index]
        quote_age = (timestamp - quote_stamp).total_seconds()
        if quote_age < 0 or quote_age > execution_quote_max_age_seconds:
            missing_quote_timestamps.add(key)
            if require_l2_execution_costs:
                missing_l2_timestamps.add(key)
            return fallback_price
        quote = ordered_quotes[quote_index][1]
        # LONG opens by buying ask and closes by selling bid; SHORT is inverse.
        buy = (direction == Direction.LONG) == is_entry
        price_key, size_key = (("ask", "ask_size") if buy else ("bid", "bid_size"))
        required_quantity = (p.fixed_quote_notional / quote[price_key]) if is_entry else quantity

        l2_index = bisect_right(l2_times, timestamp) - 1
        if l2_index >= 0:
            l2_stamp = l2_times[l2_index]
            l2_age = (timestamp - l2_stamp).total_seconds()
            if 0 <= l2_age <= execution_quote_max_age_seconds:
                book = ordered_l2[l2_index][1]
                levels = book["asks" if buy else "bids"]
                remaining = required_quantity
                notional = 0.0
                filled = 0.0
                for level_price, level_size in levels:
                    take = min(remaining, level_size)
                    notional += take * level_price
                    filled += take
                    remaining -= take
                    if remaining <= 1e-12:
                        break
                if remaining > max(1e-12, required_quantity * 1e-9):
                    missing_l2_timestamps.add(key)
                    if require_l2_execution_costs:
                        return fallback_price
                else:
                    vwap = notional / filled
                    best = levels[0][0]
                    impact = ((vwap / best) - 1.0) * 10000 if buy else ((best / vwap) - 1.0) * 10000
                    l2_impact_bps.append(max(0.0, impact))
                    observed_l2_timestamps.add(l2_stamp.isoformat())
                    observed_quote_timestamps.add(quote_stamp.isoformat())
                    return vwap
            else:
                missing_l2_timestamps.add(key)
        else:
            missing_l2_timestamps.add(key)

        if require_l2_execution_costs:
            return fallback_price
        if required_quantity > quote[size_key]:
            missing_quote_timestamps.add(key)
            return fallback_price
        observed_quote_timestamps.add(quote_stamp.isoformat())
        return quote[price_key]

    if any(not isfinite(float(rate)) for rate in rates.values()):
        raise ValueError("Funding rates must be finite")

    trades = []
    position = None
    longs = shorts = holds = evaluated = 0
    agents = build_default_agents()
    pending_predictions: list[tuple[int, str, str, str]] = []
    observations: list[AgentObservation] = []
    coverage: dict[tuple[str, str], dict[str, int]] = {}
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
        regime = canonical_regime(str(context.get("regime_detail", context.get("regime", "unknown"))))
        for result in results:
            counts = coverage.setdefault((result.agent, regime), {
                "evaluated": 0, "directional": 0, "holds": 0, "vetoes": 0, "ineligible": 0,
            })
            counts["evaluated"] += 1
            if result.veto:
                counts["vetoes"] += 1
            elif result.side == SignalSide.HOLD:
                counts["holds"] += 1
            elif result.eligible and result.side in (SignalSide.LONG, SignalSide.SHORT):
                counts["directional"] += 1
            else:
                counts["ineligible"] += 1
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
                fallback_exit = exit_price
                exit_price = execution_fill(candle.timestamp, side, qty, is_entry=False, fallback_price=fallback_exit)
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
            fallback_entry = float(nxt.open) * (
                1.0 + slippage_rate if side == Direction.LONG else 1.0 - slippage_rate
            )
            entry = execution_fill(nxt.timestamp, side, p.fixed_quote_notional / fallback_entry,
                                   is_entry=True, fallback_price=fallback_entry)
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
        fallback_exit = float(last.close) * (
            1.0 - slippage_rate if side == Direction.LONG else 1.0 + slippage_rate
        )
        exit_price = execution_fill(last.timestamp, side, qty, is_entry=False, fallback_price=fallback_exit)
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
    reliability = build_agent_regime_reliability_matrix(observations)
    coverage_rows = tuple(
        AgentReplayCoverage(
            agent=agent,
            regime=regime,
            evaluated=counts["evaluated"],
            directional_predictions=counts["directional"],
            holds=counts["holds"],
            vetoes=counts["vetoes"],
            ineligible=counts["ineligible"],
            directional_coverage=round(counts["directional"] / counts["evaluated"], 4) if counts["evaluated"] else 0.0,
            veto_rate=round(counts["vetoes"] / counts["evaluated"], 4) if counts["evaluated"] else 0.0,
        )
        for (agent, regime), counts in sorted(coverage.items())
    )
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
        performance_drift=detect_performance_drift(observations),
        regime_reliability=reliability,
        coverage_rows=coverage_rows,
        execution_cost_status=(
            "INSUFFICIENT_DATA" if require_l2_execution_costs and (not l2_by_timestamp or missing_l2_timestamps)
            else "INSUFFICIENT_DATA" if require_observed_execution_costs and (not observed_quote_timestamps or missing_quote_timestamps)
            else "OBSERVED_TOP_OF_BOOK" if observed_quote_timestamps and not missing_quote_timestamps
            else "PARTIAL_OBSERVED" if observed_quote_timestamps or missing_quote_timestamps
            else "ESTIMATED_ONLY"
        ),
        execution_cost_source=execution_source,
        observed_execution_quotes=len(observed_quote_timestamps),
        missing_execution_quote_timestamps=tuple(sorted(missing_quote_timestamps)),
        execution_cost_promotion_eligible=bool(
            require_observed_execution_costs and bool(trades) and observed_quote_timestamps and not missing_quote_timestamps
            and (not require_l2_execution_costs or (observed_l2_timestamps and not missing_l2_timestamps))
        ),
        fee_model_status="CONFIGURED_RATE_ASSUMPTION",
        fee_rate_assumption=float(p.fee_rate),
        execution_quote_max_age_seconds=float(execution_quote_max_age_seconds),
        l2_execution_cost_status=(
            "NOT_REQUESTED" if not require_l2_execution_costs else
            "OBSERVED_L2_VWAP" if observed_l2_timestamps and not missing_l2_timestamps else
            "INSUFFICIENT_L2_DATA"
        ),
        observed_l2_execution_quotes=len(observed_l2_timestamps),
        missing_l2_execution_quote_timestamps=tuple(sorted(missing_l2_timestamps)),
        estimated_l2_market_impact_bps=(sum(l2_impact_bps) / len(l2_impact_bps) if l2_impact_bps else None),
    )
