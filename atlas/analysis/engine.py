"""Build a validated market context from confirmed OHLCV and run all specialists."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite
from statistics import fmean
from time import perf_counter

from atlas.agents.base import AgentResult, SignalSide
from atlas.agents.orchestrator import WEIGHTS, decide
from atlas.agents.specialists import build_default_agents
from atlas.analysis.audit import AuditRecord, build_audit_record
from atlas.analysis.consensus_independence import (
    ConsensusIndependenceReport,
    audit_consensus,
)
from atlas.analysis.decision import DecisionSnapshot, build_decision_snapshot
from atlas.analysis.decision_history import save_engine_outputs, save_snapshot
from atlas.analysis.final_adjudicator import AdjudicatorDecision, adjudicate
from atlas.market_data.base import OHLCV
from atlas.safety import SafetyCheck, evaluate_data_quality


@dataclass(frozen=True, slots=True)
class MarketScan:
    symbol: str
    timeframe: str
    source: str
    latest_price: float
    latest_timestamp: datetime
    data_age_seconds: float
    data_quality: SafetyCheck
    context: dict[str, float | int | str | bool]
    agent_results: tuple[AgentResult, ...]
    consensus: AgentResult
    directional_signal: object
    scenarios: object = None
    final_decision: AdjudicatorDecision | None = None
    decision_history_id: int | None = None
    audit: AuditRecord | None = None
    independence_audit: ConsensusIndependenceReport | None = None

    @property
    def decision(self) -> DecisionSnapshot:
        return build_decision_snapshot(
            data_allowed=self.data_quality.allowed,
            risk_allowed=bool(self.context.get("risk_ok", False)),
            consensus=self.consensus,
            directional_signal=self.directional_signal,
            agents=self.agent_results,
            strategy_status=self.scenarios.setup_status if self.scenarios else "NOT_EVALUATED",
            strategy_candidate=self.scenarios.candidate.value
            if self.scenarios and self.scenarios.candidate
            else None,
        )


def _ema(values: list[float], period: int) -> float:
    alpha = 2.0 / (period + 1)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1.0 - alpha) * result
    return result


def _rsi(closes: list[float], period: int = 14) -> float:
    changes = [right - left for left, right in zip(closes, closes[1:], strict=False)]
    gains = [max(change, 0.0) for change in changes[-period:]]
    losses = [max(-change, 0.0) for change in changes[-period:]]
    average_gain = fmean(gains) if gains else 0.0
    average_loss = fmean(losses) if losses else 0.0
    if average_loss == 0:
        return 100.0 if average_gain > 0 else 50.0
    relative_strength = average_gain / average_loss
    return 100.0 - (100.0 / (1.0 + relative_strength))


def _build_context(candles: list[OHLCV]) -> dict[str, float | int | str | bool]:
    closes = [float(candle.close) for candle in candles]
    highs = [float(candle.high) for candle in candles]
    lows = [float(candle.low) for candle in candles]
    volumes = [float(candle.volume) for candle in candles]
    latest = candles[-1]
    price = closes[-1]
    fast = _ema(closes[-50:], 9)
    slow = _ema(closes[-100:], 21)
    rsi = _rsi(closes)

    true_ranges: list[float] = []
    for index in range(1, len(candles)):
        true_ranges.append(
            max(
                highs[index] - lows[index],
                abs(highs[index] - closes[index - 1]),
                abs(lows[index] - closes[index - 1]),
            )
        )
    atr = fmean(true_ranges[-14:])
    atr_pct = atr / price * 100.0

    previous_volume = volumes[-21:-1]
    average_volume = fmean(previous_volume) if previous_volume else 0.0
    volume_ratio = volumes[-1] / average_volume if average_volume > 0 else 0.0
    price_change_pct = (closes[-1] / closes[-2] - 1.0) * 100.0
    support = min(lows[-20:])
    resistance = max(highs[-20:])
    support_distance = max(0.0, (price - support) / price * 100.0)
    resistance_distance = max(0.0, (resistance - price) / price * 100.0)

    trend_strength = min(1.0, abs(fast - slow) / price * 250.0)
    ema_mid = _ema(closes[-100:], 21)
    ema_long = _ema(closes[-150:], 55)
    macd_values = [
        _ema(closes[max(0, index - 100) : index], 12)
        - _ema(closes[max(0, index - 100) : index], 26)
        for index in range(26, len(closes) + 1)
    ]
    macd_line = macd_values[-1]
    macd_signal = _ema(macd_values[-9:], 9)
    momentum_5 = (closes[-1] / closes[-6] - 1) * 100 if len(closes) >= 6 else 0.0
    momentum_20 = (closes[-1] / closes[-21] - 1) * 100 if len(closes) >= 21 else 0.0
    bb_mid = fmean(closes[-20:])
    bb_std = fmean([(v - bb_mid) ** 2 for v in closes[-20:]]) ** 0.5
    bb_upper, bb_lower = bb_mid + 2 * bb_std, bb_mid - 2 * bb_std
    bb_width_pct = (bb_upper - bb_lower) / bb_mid * 100 if bb_mid else 0.0
    bb_position = (price - bb_lower) / (bb_upper - bb_lower) if bb_upper > bb_lower else 0.5
    candle_range = max(float(latest.high - latest.low), 1e-12)
    candle_body = abs(float(latest.close - latest.open)) / candle_range
    upper_wick = float(latest.high - max(latest.close, latest.open)) / candle_range
    lower_wick = float(min(latest.close, latest.open) - latest.low) / candle_range
    close_location = float(latest.close - latest.low) / candle_range
    recent_high = max(highs[-21:-1])
    recent_low = min(lows[-21:-1])
    breakout_up = price > recent_high
    breakout_down = price < recent_low
    volume_confirmation = volume_ratio >= 1.5
    regime_detail = (
        "strong_trend"
        if trend_strength >= 0.45
        else "trend"
        if trend_strength >= 0.25
        else "range"
        if bb_width_pct <= 4.0
        else "volatile_range"
    )
    if breakout_up or breakout_down:
        regime_detail = "breakout"
    volatility_regime = "high" if atr_pct >= 3.0 else "elevated" if atr_pct >= 1.5 else "normal"
    squeeze = bb_width_pct <= 2.0
    if fast > slow and price >= fast:
        regime = "bullish"
    elif fast < slow and price <= fast:
        regime = "bearish"
    else:
        regime = "neutral"

    if price > max(highs[-21:-1]):
        price_action, structure = "bullish", "bullish"
    elif price < min(lows[-21:-1]):
        price_action, structure = "bearish", "bearish"
    elif latest.close > latest.open:
        price_action, structure = "bullish", "neutral"
    elif latest.close < latest.open:
        price_action, structure = "bearish", "neutral"
    else:
        price_action, structure = "neutral", "neutral"

    volume_direction = (
        "bullish"
        if latest.close > latest.open
        else ("bearish" if latest.close < latest.open else "neutral")
    )
    return {
        "regime": regime,
        "regime_detail": regime_detail,
        "volatility_regime": volatility_regime,
        "bollinger_width_pct": bb_width_pct,
        "squeeze": squeeze,
        "trend_strength": trend_strength,
        "ema_fast": fast,
        "ema_slow": slow,
        "ema_mid": ema_mid,
        "ema_long": ema_long,
        "macd_line": macd_line,
        "macd_histogram": macd_line - macd_signal,
        "momentum_5_pct": momentum_5,
        "momentum_20_pct": momentum_20,
        "bollinger_position": bb_position,
        "candle_body_ratio": candle_body,
        "upper_wick_ratio": upper_wick,
        "lower_wick_ratio": lower_wick,
        "close_location": close_location,
        "breakout_up": breakout_up,
        "breakout_down": breakout_down,
        "volume_confirmation": volume_confirmation,
        "rsi": rsi,
        "price_action_signal": price_action,
        "market_structure": structure,
        "support_distance_pct": support_distance,
        "resistance_distance_pct": resistance_distance,
        "sr_threshold_pct": 0.5,
        "volume_ratio": volume_ratio,
        "volume_direction": volume_direction,
        "price_change_pct": price_change_pct,
        "atr_pct": atr_pct,
        "max_atr_pct": 5.0,
        "risk_ok": isfinite(atr_pct) and atr_pct <= 5.0,
        # Wallet balances, account equity and exchange positions are intentionally
        # excluded from the market-analysis context and specialist decision path.
    }


def _timeframe_seconds(timeframe: str) -> int | None:
    match = re.fullmatch(r"([1-9][0-9]*)(m|h|d|w)", timeframe.strip().lower())
    if match is None:
        return None
    return int(match.group(1)) * {"m": 60, "h": 3600, "d": 86400, "w": 604800}[match.group(2)]


def analyze_candles(
    candles: list[OHLCV],
    *,
    max_age_seconds: int = 120,
    now: datetime | None = None,
    market_metrics: dict[str, float | int] | None = None,
    verified_futures_provider: str | None = None,
    required_evidence: tuple[str, ...] | list[str] = (),
    order_book_gate: dict[str, object] | None = None,
) -> MarketScan:
    if len(candles) < 30:
        raise ValueError("At least 30 confirmed candles are required for agent analysis")
    if max_age_seconds <= 0:
        raise ValueError("max_age_seconds must be positive")
    if not isinstance(required_evidence, (tuple, list)):
        raise ValueError("required_evidence must be a tuple or list of evidence names")
    if any(not isinstance(item, str) or not item.strip() for item in required_evidence):
        raise ValueError("required_evidence contains an invalid evidence name")
    normalized_requirements = tuple(item.strip().lower() for item in required_evidence)
    if len(set(normalized_requirements)) != len(normalized_requirements):
        raise ValueError("required_evidence contains duplicate names")
    unsupported_requirements = set(normalized_requirements) - {"order_book"}
    if unsupported_requirements:
        raise ValueError(
            "Unsupported required evidence: " + ", ".join(sorted(unsupported_requirements))
        )
    requires_order_book = "order_book" in normalized_requirements
    ordered = sorted(candles, key=lambda candle: candle.timestamp)
    for candle in ordered:
        if candle.timestamp.tzinfo is None or candle.timestamp.utcoffset() is None:
            raise ValueError("Candle set contains invalid timestamps or OHLCV values")
        try:
            values = tuple(
                float(v)
                for v in (candle.open, candle.high, candle.low, candle.close, candle.volume)
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Candle set contains non-finite OHLCV values") from exc
        if not all(isfinite(v) for v in values):
            raise ValueError("Candle set contains non-finite OHLCV values")
        open_price, high, low, close, volume = values
        if (
            min(open_price, high, low, close) <= 0
            or volume < 0
            or high < max(open_price, close)
            or low > min(open_price, close)
            or high < low
        ):
            raise ValueError("Candle set contains inconsistent OHLCV values")
        if not candle.symbol.strip() or not candle.timeframe.strip() or not candle.source.strip():
            raise ValueError("Candle set contains invalid metadata")
    if len({c.timestamp for c in ordered}) != len(ordered):
        raise ValueError("Candle set contains duplicate timestamps")
    latest = ordered[-1]
    current_time = now or datetime.now(UTC)
    if current_time.tzinfo is None or current_time.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if any((c.timestamp - current_time).total_seconds() > 5 for c in ordered):
        raise ValueError("Candle set contains future timestamp")
    interval = _timeframe_seconds(latest.timeframe)
    close_time = latest.timestamp + timedelta(seconds=interval) if interval else latest.timestamp
    age_seconds = max(0.0, (current_time - close_time).total_seconds())
    source = latest.source
    valid_sources = len({c.source for c in ordered}) == 1 and bool(source)
    valid_symbols = len({c.symbol for c in ordered}) == 1
    valid_timeframes = len({c.timeframe for c in ordered}) == 1
    cadence_valid = interval is None or all(
        (b.timestamp - a.timestamp).total_seconds() <= interval * 2.5
        for a, b in zip(ordered[:-1], ordered[1:], strict=True)
    )
    context = _build_context(ordered)
    allowed_metrics = {
        "funding_rate",
        "open_interest",
        "order_flow_imbalance",
        "spread_pct",
        "liquidation_imbalance",
        "liquidation_count",
        "open_interest_change_pct",
        "sentiment_score",
        "exchange_maintenance_margin_rate",
        "exchange_initial_margin_rate",
        "exchange_risk_tier",
    }
    for key, value in (market_metrics or {}).items():
        if key not in allowed_metrics:
            raise ValueError(f"Unsupported market metric: {key}")
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not isfinite(float(value))
        ):
            raise ValueError(f"Invalid market metric: {key}")
        if key in {"order_flow_imbalance", "liquidation_imbalance"} and not -1 <= value <= 1:
            raise ValueError(f"Market metric outside valid range: {key}")
        if (
            key in {"open_interest", "liquidation_count", "exchange_risk_tier", "spread_pct"}
            and value < 0
        ):
            raise ValueError(f"Market metric outside valid range: {key}")
        context[key] = float(value)
    # Legacy OKX swap support remains strict. Other futures providers are
    # accepted only when the caller supplies a descriptor obtained from the
    # instantiated adapter's verified market_type + capabilities contract.
    verified_source = {
        "bybit:linear": ("bybit", lambda symbol: symbol.endswith("USDT")),
        "bitget:usdt_futures": (
            "bitget",
            lambda symbol: symbol.endswith("USDT") or symbol.endswith("-USDT-SWAP"),
        ),
        "okx:swap": ("okx", lambda symbol: symbol.endswith("-USDT-SWAP")),
    }
    provider_rule = verified_source.get(verified_futures_provider or "")
    provider_supported = (source == "okx" and latest.symbol.endswith("-USDT-SWAP")) or (
        provider_rule is not None and source == provider_rule[0] and provider_rule[1](latest.symbol)
    )
    quality = evaluate_data_quality(
        is_valid=valid_sources and valid_symbols and valid_timeframes and cadence_valid,
        is_stale=age_seconds > max_age_seconds,
        is_supported=provider_supported,
        source_is_mock=source.lower().startswith("mock"),
    )

    order_book_gate_ok = not requires_order_book
    order_book_gate_reasons: tuple[str, ...] = ()
    context["order_book_required"] = requires_order_book
    context["order_book_gate_state"] = "NOT_REQUIRED" if not requires_order_book else "BLOCKED"
    if requires_order_book:
        gate = order_book_gate if isinstance(order_book_gate, dict) else {}
        reasons: list[str] = []
        age = gate.get("event_age_seconds")
        sequence = gate.get("last_sequence")
        age_valid = (
            isinstance(age, (int, float))
            and not isinstance(age, bool)
            and isfinite(float(age))
            and 0 <= float(age) <= 2.0
        )
        sequence_valid = (
            isinstance(sequence, int) and not isinstance(sequence, bool) and sequence >= 0
        )
        gate_checks = {
            "pit_eligible": gate.get("pit_eligible") is True,
            "state": gate.get("state") == "PASS",
            "source": gate.get("source") == "bybit",
            "instrument": gate.get("instrument") == latest.symbol,
            "sequence_state": gate.get("sequence_state") == "SYNCHRONIZED",
            "last_event_kind": gate.get("last_event_kind") in {"SNAPSHOT", "BYBIT_DELTA"},
            "sequence": sequence_valid,
            "freshness": age_valid,
            "journal_hash": gate.get("journal_hash_valid") is True,
            "clock_authority": gate.get("clock_authority_allowed") is True,
        }
        reasons.extend(
            f"order_book_gate:{name}_failed" for name, passed in gate_checks.items() if not passed
        )
        supplied_reasons = gate.get("reasons", ())
        if isinstance(supplied_reasons, (list, tuple)):
            reasons.extend(
                f"order_book_gate:{str(item)[:160]}"
                for item in supplied_reasons
                if isinstance(item, str) and item.strip()
            )
        order_book_gate_ok = not reasons
        order_book_gate_reasons = tuple(dict.fromkeys(reasons))
        context["order_book_gate_state"] = "PASS" if order_book_gate_ok else "BLOCKED"
        if isinstance(age, (int, float)) and not isinstance(age, bool) and isfinite(float(age)):
            context["order_book_event_age_seconds"] = float(age)
        if sequence_valid:
            context["order_book_sequence"] = sequence
        if not order_book_gate_ok:
            context["risk_ok"] = False

    evidence_allowed = quality.allowed and order_book_gate_ok
    # Run the fixed fifteen-specialist roster once, in stable order. Never
    # silently accept a partial roster or a duplicate identity.
    specialists = build_default_agents()
    names = tuple(agent.name for agent in specialists)
    if len(specialists) != 15 or len(set(names)) != 15 or set(names) != set(WEIGHTS):
        raise RuntimeError("Specialist roster mismatch; analysis run rejected")

    execution_ms: dict[str, float] = {}
    failed_specialists: list[str] = []
    collected: list[AgentResult] = []
    for agent in specialists:
        started = perf_counter()
        try:
            report = agent.analyze(dict(context))
            if (
                not isinstance(report, AgentResult)
                or report.agent != agent.name
                or not isinstance(report.side, SignalSide)
                or not isinstance(report.eligible, bool)
                or not isinstance(report.veto, bool)
                or not isinstance(report.score, (int, float))
                or isinstance(report.score, bool)
                or not isfinite(float(report.score))
                or not 0 <= float(report.score) <= 1
                or (report.eligible and report.side == SignalSide.HOLD)
                or not isinstance(report.reasons, tuple)
                or any(not isinstance(reason, str) for reason in report.reasons)
            ):
                raise ValueError("invalid specialist report contract")
        except Exception as exc:
            failed_specialists.append(agent.name)
            detail = str(exc).replace("\r", " ").replace("\n", " ")[:160]
            reason = f"specialist execution/contract failure ({type(exc).__name__})"
            if detail:
                reason = f"{reason}: {detail}"
            report = AgentResult(
                agent.name,
                SignalSide.HOLD,
                0.0,
                False,
                True,
                (reason + "; run vetoed",),
            )
        finally:
            execution_ms[agent.name] = (perf_counter() - started) * 1000.0
        collected.append(report)

    results = tuple(collected)
    independence_audit = audit_consensus(results)
    adjudication_reports = list(results)
    if not quality.allowed:
        data_veto = AgentResult("data_quality", SignalSide.HOLD, 0.0, False, True, quality.reasons)
        adjudication_reports.append(data_veto)
    if requires_order_book and not order_book_gate_ok:
        order_book_veto = AgentResult(
            "order_book_quality",
            SignalSide.HOLD,
            0.0,
            False,
            True,
            order_book_gate_reasons or ("required order-book PIT gate unavailable",),
        )
        adjudication_reports.append(order_book_veto)
    if independence_audit.status != "VALID":
        independence_veto = AgentResult(
            "consensus_independence",
            SignalSide.HOLD,
            0.0,
            False,
            True,
            (f"Consensus independence audit rejected: {independence_audit.status}",),
        )
        adjudication_reports.append(independence_veto)
    # Both the orchestrator and final adjudicator receive identical hard vetoes.
    adjudication_results = tuple(adjudication_reports)
    consensus = decide(adjudication_results)
    from atlas.trading.signals import generate_signal

    directional_signal = generate_signal(ordered, data_valid=evidence_allowed)
    from atlas.trading.strategy_plans import build_futures_scenarios

    scenarios = None
    if evidence_allowed:
        try:
            scenarios = build_futures_scenarios(ordered, data_valid=True)
        except ValueError:
            scenarios = None
    final_decision = adjudicate(adjudication_results, context)
    audit = build_audit_record(
        candles=ordered,
        context=context,
        results=results,
        consensus=consensus,
        final_decision=final_decision,
        execution_ms=execution_ms,
        failed_specialists=tuple(failed_specialists),
    )
    history_context = dict(context)
    history_context.update(
        {
            "audit_run_id": audit.run_id,
            "audit_engine_version": audit.engine_version,
            "audit_input_sha256": audit.input_sha256,
            "audit_output_sha256": audit.output_sha256,
            "consensus_independence_status": independence_audit.status,
            "consensus_independence_score": independence_audit.independence_score,
        }
    )
    history_id = save_snapshot(
        symbol=latest.symbol,
        timeframe=latest.timeframe,
        timestamp=latest.timestamp,
        price=float(latest.close),
        context=history_context,
        specialists=results,
        decision=final_decision,
        specialist_execution_ms=execution_ms,
    )
    save_engine_outputs(
        history_id=history_id,
        analysis_run_id=f"{audit.run_id}:{history_id}",
        input_sha256=audit.input_sha256,
        output_sha256=audit.output_sha256,
        directional_signal=directional_signal,
        scenarios=scenarios,
    )
    return MarketScan(
        symbol=latest.symbol,
        timeframe=latest.timeframe,
        source=source,
        latest_price=float(latest.close),
        latest_timestamp=latest.timestamp,
        data_age_seconds=age_seconds,
        data_quality=quality,
        context=context,
        agent_results=results,
        consensus=consensus,
        directional_signal=directional_signal,
        scenarios=scenarios,
        final_decision=final_decision,
        decision_history_id=history_id,
        audit=audit,
        independence_audit=independence_audit,
    )
