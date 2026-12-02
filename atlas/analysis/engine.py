"""Build a validated market context from confirmed OHLCV and run all specialists."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite
from statistics import fmean

from atlas.analysis.data_integrity import validate_candles
from atlas.analysis.evidence import Evidence, EvidenceSummary, aggregate_evidence
from atlas.analysis.regime import classify_regime
from atlas.agents.base import AgentResult, SignalSide
from atlas.agents.orchestrator import decide
from atlas.agents.specialists import build_default_agents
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
    evidence: EvidenceSummary
    integrity_warnings: tuple[str, ...]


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
    return 100.0 - (100.0 / (1.0 + average_gain / average_loss))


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

    true_ranges = [
        max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        for i in range(1, len(candles))
    ]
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

    volume_direction = "bullish" if latest.close > latest.open else (
        "bearish" if latest.close < latest.open else "neutral"
    )
    return {
        "regime": regime, "trend_strength": trend_strength, "ema_fast": fast,
        "ema_slow": slow, "rsi": rsi, "price_action_signal": price_action,
        "market_structure": structure, "support_distance_pct": support_distance,
        "resistance_distance_pct": resistance_distance, "sr_threshold_pct": 0.5,
        "volume_ratio": volume_ratio, "volume_direction": volume_direction,
        "price_change_pct": price_change_pct, "atr_pct": atr_pct,
        "max_atr_pct": 5.0, "risk_ok": isfinite(atr_pct) and atr_pct <= 5.0,
    }


def _build_evidence(
    results: tuple[AgentResult, ...], *, current_regime: str
) -> list[Evidence]:
    """Collapse correlated OHLCV agents and exclude regime-incompatible evidence."""
    source_groups = {
        "market_regime": "ohlcv_price",
        "trend_analysis": "ohlcv_price",
        "technical_analysis": "ohlcv_price",
        "price_action": "ohlcv_price",
        "market_structure": "ohlcv_price",
        "support_resistance": "ohlcv_price",
        "volume_analysis": "ohlcv_price",
        "order_flow": "order_book",
        "open_interest": "open_interest",
        "funding_rate": "funding",
        "liquidation_analysis": "liquidations",
        "sentiment": "sentiment",
    }
    regime_affinity = {
        "market_regime": {"trend_up", "trend_down"},
        "trend_analysis": {"trend_up", "trend_down"},
        "technical_analysis": {"range_or_transition", "low_activity"},
        "support_resistance": {"range_or_transition", "low_activity"},
        "volume_analysis": {"trend_up", "trend_down", "high_volatility"},
    }
    evidence = []
    for result in results:
        group = source_groups.get(result.agent)
        if group is None or not result.eligible or result.side == SignalSide.HOLD:
            continue
        allowed_regimes = regime_affinity.get(result.agent)
        evidence_regime = "any"
        if allowed_regimes:
            evidence_regime = current_regime if current_regime in allowed_regimes else "incompatible"
        evidence.append(Evidence(
            name=result.agent,
            direction=1 if result.side == SignalSide.LONG else -1,
            strength=result.score,
            # Provisional heuristic until per-feed provenance and calibration exist.
            quality=0.70,
            source_group=group,
            regime=evidence_regime,
        ))
    return evidence


def analyze_candles(
    candles: list[OHLCV],
    *,
    max_age_seconds: int = 120,
    now: datetime | None = None,
    market_metrics: dict[str, float | int] | None = None,
) -> MarketScan:
    if len(candles) < 30:
        raise ValueError("At least 30 confirmed candles are required for agent analysis")
    if max_age_seconds <= 0:
        raise ValueError("max_age_seconds must be positive")

    current_time = now or datetime.now(UTC)
    if current_time.tzinfo is None or current_time.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    integrity = validate_candles(candles, now=current_time)
    if not integrity.valid:
        raise ValueError("Market candle integrity failure: " + "; ".join(integrity.errors))
    ordered = sorted(candles, key=lambda candle: candle.timestamp)
    latest = ordered[-1]
    age_seconds = max(0.0, (current_time - latest.timestamp).total_seconds())
    source = latest.source
    valid_sources = len({candle.source for candle in ordered}) == 1 and bool(source)
    valid_symbols = len({candle.symbol for candle in ordered}) == 1
    valid_timeframes = len({candle.timeframe for candle in ordered}) == 1

    context = _build_context(ordered)
    allowed_metrics = {
        "funding_rate", "open_interest", "order_flow_imbalance",
        "liquidation_imbalance", "liquidation_count",
    }
    for key, value in (market_metrics or {}).items():
        if key not in allowed_metrics:
            raise ValueError(f"Unsupported market metric: {key}")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
            raise ValueError(f"Invalid market metric: {key}")
        if key in {"order_flow_imbalance", "liquidation_imbalance"} and not -1 <= value <= 1:
            raise ValueError(f"Market metric outside valid range: {key}")
        if key == "open_interest" and value < 0:
            raise ValueError("Open interest cannot be negative")
        context[key] = float(value)

    quality = evaluate_data_quality(
        is_valid=valid_sources and valid_symbols and valid_timeframes,
        is_stale=age_seconds > max_age_seconds,
        is_supported=source == "okx" and latest.symbol.endswith("-USDT-SWAP"),
        source_is_mock=source.lower().startswith("mock"),
    )
    regime = classify_regime(
        ema_fast=float(context["ema_fast"]),
        ema_slow=float(context["ema_slow"]),
        atr_pct=float(context["atr_pct"]),
        trend_strength=float(context["trend_strength"]),
        volume_ratio=float(context["volume_ratio"]),
    )
    context["regime_label"] = regime.label
    context["regime_confidence"] = regime.confidence

    results = tuple(agent.analyze(context) for agent in build_default_agents())
    evidence = aggregate_evidence(
        _build_evidence(results, current_regime=regime.label),
        current_regime=regime.label,
    )

    gates = list(results)
    if not quality.allowed:
        gates.append(AgentResult(
            agent="data_quality", side=SignalSide.HOLD, score=0.0,
            eligible=False, veto=True, reasons=quality.reasons,
        ))
    elif not evidence.accepted:
        gates.append(AgentResult(
            agent="evidence_quality", side=SignalSide.HOLD, score=0.0,
            eligible=False, veto=True,
            reasons=evidence.reasons or ("insufficient independent evidence",),
        ))
    else:
        evidence_side = SignalSide.LONG if evidence.direction == "LONG" else SignalSide.SHORT
        directional = [r for r in results if r.eligible and r.side != SignalSide.HOLD]
        long_score = sum(r.score for r in directional if r.side == SignalSide.LONG)
        short_score = sum(r.score for r in directional if r.side == SignalSide.SHORT)
        raw_side = SignalSide.LONG if long_score > short_score else (
            SignalSide.SHORT if short_score > long_score else SignalSide.HOLD
        )
        if raw_side != evidence_side:
            gates.append(AgentResult(
                agent="evidence_quality", side=SignalSide.HOLD, score=0.0,
                eligible=False, veto=True,
                reasons=("independent evidence conflicts with specialist consensus",),
            ))

    consensus = decide(gates)
    return MarketScan(
        symbol=latest.symbol, timeframe=latest.timeframe, source=source,
        latest_price=float(latest.close), latest_timestamp=latest.timestamp,
        data_age_seconds=age_seconds, data_quality=quality, context=context,
        agent_results=results, consensus=consensus, evidence=evidence,
        integrity_warnings=integrity.warnings,
    )
