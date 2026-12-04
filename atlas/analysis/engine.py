"""Build a validated market context from confirmed OHLCV and run all specialists."""

from __future__ import annotations

import re
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite
from statistics import fmean
from time import perf_counter

from atlas.agents.base import AgentResult, SignalSide
from atlas.agents.orchestrator import WEIGHTS, decide
from atlas.agents.specialists import build_default_agents
from atlas.analysis.audit import AuditRecord, build_audit_record
from atlas.analysis.agent_intelligence_bridge import (
    AgentIntelligenceLink, build_agent_intelligence_links,
    serialize_agent_intelligence_links,
)
from atlas.analysis.decision import DecisionSnapshot, build_decision_snapshot
from atlas.analysis.decision_history import save_snapshot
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
    context: dict[str, float | str | bool]
    agent_results: tuple[AgentResult, ...]
    consensus: AgentResult
    directional_signal: object
    scenarios: object = None
    final_decision: AdjudicatorDecision | None = None
    decision_history_id: int | None = None
    audit: AuditRecord | None = None
    intelligence_links: tuple[AgentIntelligenceLink, ...] = ()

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


def _build_context(candles: list[OHLCV]) -> dict[str, float | str | bool]:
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

    # Window-anchored VWAP: anchor is the first supplied candle, never an
    # inferred exchange session. Diagnostics use only this ordered candle window.
    typical_prices = [
        (high + low + close) / 3.0
        for high, low, close in zip(highs, lows, closes, strict=True)
    ]
    total_volume = sum(volumes)
    cumulative_vwaps: list[float] = []
    cumulative_pv = cumulative_volume = 0.0
    for typical, volume in zip(typical_prices, volumes, strict=True):
        cumulative_pv += typical * volume
        cumulative_volume += volume
        cumulative_vwaps.append(
            cumulative_pv / cumulative_volume if cumulative_volume > 0 else float("nan")
        )

    if total_volume > 0 and cumulative_vwaps[-1] > 0:
        window_vwap = cumulative_vwaps[-1]
        weighted_variance = sum(
            volume * (typical - window_vwap) ** 2
            for typical, volume in zip(typical_prices, volumes, strict=True)
        ) / total_volume
        window_vwap_stdev = max(0.0, weighted_variance) ** 0.5
        window_vwap_distance_pct = (price / window_vwap - 1.0) * 100.0
        window_vwap_slope_pct = (
            (cumulative_vwaps[-1] / cumulative_vwaps[-2] - 1.0) * 100.0
            if len(cumulative_vwaps) > 1 and isfinite(cumulative_vwaps[-2])
            and cumulative_vwaps[-2] > 0
            else 0.0
        )
        window_vwap_valid = True
    else:
        window_vwap = window_vwap_stdev = 0.0
        window_vwap_distance_pct = window_vwap_slope_pct = 0.0
        window_vwap_valid = False

    # A small neutral band avoids classifying floating-point noise as a trend.
    # A cross is reported only when two consecutive supplied closes straddle
    # their respective cumulative VWAPs; no future candle is consulted.
    vwap_neutral_pct = 0.02
    if window_vwap_valid:
        window_vwap_position = (
            "above" if window_vwap_distance_pct > vwap_neutral_pct
            else "below" if window_vwap_distance_pct < -vwap_neutral_pct
            else "at"
        )
        window_vwap_slope_direction = (
            "rising" if window_vwap_slope_pct > vwap_neutral_pct
            else "falling" if window_vwap_slope_pct < -vwap_neutral_pct
            else "flat"
        )
        previous_vwap = cumulative_vwaps[-2] if len(cumulative_vwaps) > 1 else float("nan")
        if len(closes) > 1 and isfinite(previous_vwap) and previous_vwap > 0:
            if closes[-2] <= previous_vwap and price > window_vwap:
                window_vwap_cross = "reclaim"
            elif closes[-2] >= previous_vwap and price < window_vwap:
                window_vwap_cross = "rejection"
            else:
                window_vwap_cross = "none"
        else:
            window_vwap_cross = "unavailable"
    else:
        window_vwap_position = window_vwap_slope_direction = "unavailable"
        window_vwap_cross = "unavailable"
    window_vwap_volume_confirmed = bool(
        window_vwap_valid and volumes[-1] > 0 and volume_confirmation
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
        "window_vwap": window_vwap,
        "window_vwap_stdev": window_vwap_stdev,
        "window_vwap_upper_1": window_vwap + window_vwap_stdev,
        "window_vwap_lower_1": window_vwap - window_vwap_stdev,
        "window_vwap_upper_2": window_vwap + 2.0 * window_vwap_stdev,
        "window_vwap_lower_2": window_vwap - 2.0 * window_vwap_stdev,
        "window_vwap_distance_pct": window_vwap_distance_pct,
        "window_vwap_slope_pct": window_vwap_slope_pct,
        "window_vwap_valid": window_vwap_valid,
        "window_vwap_anchor_timestamp": candles[0].timestamp.isoformat(),
        "window_vwap_position": window_vwap_position,
        "window_vwap_slope_direction": window_vwap_slope_direction,
        "window_vwap_cross": window_vwap_cross,
        "window_vwap_volume_confirmed": window_vwap_volume_confirmed,
        "window_vwap_neutral_band_pct": vwap_neutral_pct,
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
    futures_risk_validated: bool | None = None,
    futures_risk_reasons: tuple[str, ...] = (),
    sentiment_scope: str | None = None,
) -> MarketScan:
    if len(candles) < 30:
        raise ValueError("At least 30 confirmed candles are required for agent analysis")
    if max_age_seconds <= 0:
        raise ValueError("max_age_seconds must be positive")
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
    # ATR is only a volatility constraint, not a Futures risk approval. The
    # mobile Futures route supplies an independently validated Mark/Index,
    # derivatives snapshot and exchange risk tiers before risk_ok can pass.
    volatility_risk_ok = bool(context.get("risk_ok", False))
    if futures_risk_validated is not None:
        context["volatility_risk_ok"] = volatility_risk_ok
        context["futures_risk_validated"] = bool(futures_risk_validated)
        context["futures_risk_reasons"] = tuple(str(x) for x in futures_risk_reasons)
        context["risk_ok"] = volatility_risk_ok and bool(futures_risk_validated)
    # Use the standalone, validated indicator suite for mature candle windows.
    # For shorter legacy windows, retain the existing context calculations.
    if len(ordered) >= 60:
        import pandas as pd
        from atlas.analysis.indicators import analyze_indicators, _atr
        indicator_frame = pd.DataFrame({
            "high": [float(c.high) for c in ordered],
            "low": [float(c.low) for c in ordered],
            "close": [float(c.close) for c in ordered],
        })
        suite = analyze_indicators(indicator_frame)
        atr_history = (_atr(indicator_frame, 14) / indicator_frame["close"] * 100).dropna().tail(20).tolist()
        from atlas.analysis.fusion import fuse_indicators
        from atlas.analysis.regime import classify_regime
        fusion = fuse_indicators(suite)
        regime_snapshot = classify_regime(suite, atr_pct_history=tuple(float(v) for v in atr_history))
        context.update({
            "indicator_fusion_score": fusion.score,
            "indicator_fusion_bias": fusion.bias,
            "indicator_fusion_conflict": fusion.conflict,
            "indicator_regime": regime_snapshot.regime,
            "indicator_regime_confidence": regime_snapshot.confidence,
            "indicator_trend_direction": regime_snapshot.trend_direction,
            "indicator_compression": regime_snapshot.compression,
            "indicator_expansion": regime_snapshot.expansion,
            "indicator_atr_baseline_pct": regime_snapshot.baseline_atr_pct if regime_snapshot.baseline_atr_pct is not None else "N/A",
            "indicator_atr_recent_pct": regime_snapshot.recent_atr_pct if regime_snapshot.recent_atr_pct is not None else "N/A",
            "indicator_atr_ratio": regime_snapshot.atr_ratio if regime_snapshot.atr_ratio is not None else "N/A",
            "rsi": suite.rsi_14,
            "macd_line": suite.macd,
            "macd_histogram": suite.macd_histogram,
            "atr_pct": suite.atr_pct,
            "adx_14": suite.adx_14,
            "plus_di_14": suite.plus_di_14,
            "minus_di_14": suite.minus_di_14,
            "indicator_momentum_regime": suite.momentum_regime,
            "indicator_trend_strength": suite.trend_strength,
            "indicator_volatility_regime": suite.volatility_regime,
        })
    allowed_metrics = {
        "funding_rate",
        "open_interest",
        "order_flow_imbalance",
        "liquidation_imbalance",
        "liquidation_count",
        "open_interest_change_pct",
        "sentiment_score",
        "exchange_maintenance_margin_rate",
        "exchange_initial_margin_rate",
        "exchange_risk_tier",
        "mark_price",
        "index_price",
        "mark_index_basis_pct",
        "spread_pct",
    }
    if sentiment_scope is not None:
        if sentiment_scope not in {"global_crypto_market", "symbol_specific"}:
            raise ValueError("Unsupported sentiment scope")
        context["sentiment_scope"] = sentiment_scope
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
        if key in {"open_interest", "liquidation_count", "exchange_risk_tier"} and value < 0:
            raise ValueError(f"Market metric outside valid range: {key}")
        context[key] = float(value)
    # Legacy OKX swap support remains strict. Other futures providers are
    # accepted only when the caller supplies a descriptor obtained from the
    # instantiated adapter's verified market_type + capabilities contract.
    verified_source = {
        "bybit:linear": ("bybit", lambda symbol: symbol.endswith("USDT")),
        "bitget:usdt_futures": ("bitget", lambda symbol: symbol.endswith("USDT")),
        "okx:swap": ("okx", lambda symbol: symbol.endswith("-USDT-SWAP")),
    }
    provider_rule = verified_source.get(verified_futures_provider or "")
    provider_supported = (
        source == "okx" and latest.symbol.endswith("-USDT-SWAP")
    ) or (
        provider_rule is not None
        and source == provider_rule[0]
        and provider_rule[1](latest.symbol)
    )
    quality = evaluate_data_quality(
        is_valid=valid_sources and valid_symbols and valid_timeframes and cadence_valid,
        is_stale=age_seconds > max_age_seconds,
        is_supported=provider_supported,
        source_is_mock=source.lower().startswith("mock"),
    )
    # Stable identity for this exact input batch. Downstream UI/audit components
    # can now detect when indicators and agent decisions came from different data.
    snapshot_material = "|".join((
        source.strip().lower(), latest.symbol.strip().upper(), latest.timeframe,
        ordered[0].timestamp.isoformat(), latest.timestamp.isoformat(), str(len(ordered)),
    ))
    market_snapshot_id = hashlib.sha256(snapshot_material.encode("utf-8")).hexdigest()[:24]
    context.update({
        "market_snapshot_id": market_snapshot_id,
        "snapshot_provider": source,
        "snapshot_symbol": latest.symbol,
        "snapshot_timeframe": latest.timeframe,
        "snapshot_last_candle_timestamp": latest.timestamp.isoformat(),
        "snapshot_received_at": current_time.isoformat(),
        "snapshot_candle_count": len(ordered),
        "snapshot_data_age_seconds": round(age_seconds, 3),
        "snapshot_status": "VALID" if quality.allowed else "BLOCKED",
    })
    # Run the fixed fifteen-specialist roster once, in stable order. Never
    # silently accept a partial roster or a duplicate identity.
    specialists = build_default_agents()
    names = tuple(agent.name for agent in specialists)
    if len(specialists) != 15 or len(set(names)) != 15 or set(names) != set(WEIGHTS):
        raise RuntimeError("Specialist roster mismatch; analysis run rejected")

    # Specialists are independent read-only analyses over an immutable context
    # snapshot. Execute with bounded parallelism while preserving roster order.
    from concurrent.futures import ThreadPoolExecutor


    def run_specialist(agent):
        started = perf_counter()
        failed = False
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
        except Exception:
            failed = True
            report = AgentResult(
                agent.name, SignalSide.HOLD, 0.0, False, True,
                ("specialist execution/contract failure; run vetoed",),
            )
        elapsed = (perf_counter() - started) * 1000.0
        return report, elapsed, failed



    with ThreadPoolExecutor(max_workers=min(5, len(specialists)),
                            thread_name_prefix="atlas-agent") as executor:
        packets = tuple(executor.map(run_specialist, specialists))
    results = tuple(packet[0] for packet in packets)
    execution_ms = {agent.name: packet[1] for agent, packet in zip(specialists, packets, strict=True)}
    failed_specialists = [agent.name for agent, packet in zip(specialists, packets, strict=True) if packet[2]]
    consensus = decide(results)
    adjudication_results = results
    if not quality.allowed:
        data_veto = AgentResult("data_quality", SignalSide.HOLD, 0.0, False, True, quality.reasons)
        consensus = decide((*results, data_veto))
        # The independent adjudicator must receive the same hard data-quality veto.
        # Otherwise stale/unsupported data could still produce a DECIDED direction.
        adjudication_results = (*results, data_veto)
    from atlas.trading.signals import generate_signal

    directional_signal = generate_signal(ordered, data_valid=quality.allowed)
    from atlas.trading.strategy_plans import build_futures_scenarios

    scenarios = None
    if quality.allowed:
        try:
            scenarios = build_futures_scenarios(ordered, data_valid=True)
        except ValueError:
            scenarios = None
    final_decision = adjudicate(adjudication_results, context)
    intelligence_links = build_agent_intelligence_links(results, consensus, final_decision)
    context["agent_intelligence_links"] = serialize_agent_intelligence_links(intelligence_links)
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
    history_context.update({
        "audit_run_id": audit.run_id,
        "audit_engine_version": audit.engine_version,
        "audit_input_sha256": audit.input_sha256,
        "audit_output_sha256": audit.output_sha256,
    })
    history_id = save_snapshot(
        symbol=latest.symbol,
        timeframe=latest.timeframe,
        timestamp=latest.timestamp,
        price=float(latest.close),
        context=history_context,
        specialists=results,
        decision=final_decision,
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
        intelligence_links=intelligence_links,
    )
