"""Build a validated market context from confirmed OHLCV and run all specialists."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite
from statistics import fmean

from atlas.analysis.data_integrity import validate_candles
from atlas.agents.base import AgentResult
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
        "trend_strength": trend_strength,
        "ema_fast": fast,
        "ema_slow": slow,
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

    ordered = sorted(candles, key=lambda candle: candle.timestamp)
    if any(
        candle.timestamp.tzinfo is None
        or candle.timestamp.utcoffset() is None
        or candle.close <= 0
        or candle.high <= 0
        or candle.low <= 0
        or candle.volume < 0
        for candle in ordered
    ):
        raise ValueError("Candle set contains invalid timestamps or OHLCV values")
    if len({candle.timestamp for candle in ordered}) != len(ordered):
        raise ValueError("Candle set contains duplicate timestamps")

    current_time = now or datetime.now(UTC)
    integrity = validate_candles(ordered, now=current_time)
    if not integrity.valid:
        raise ValueError("Market candle integrity failure: " + "; ".join(integrity.errors))
    latest = ordered[-1]
    if current_time.tzinfo is None or current_time.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    age_seconds = max(0.0, (current_time - latest.timestamp).total_seconds())
    source = latest.source
    valid_sources = len({candle.source for candle in ordered}) == 1 and bool(source)
    valid_symbols = len({candle.symbol for candle in ordered}) == 1
    valid_timeframes = len({candle.timeframe for candle in ordered}) == 1

    context = _build_context(ordered)
    allowed_metrics = {
        "funding_rate",
        "open_interest",
        "order_flow_imbalance",
        "liquidation_imbalance",
        "liquidation_count",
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
        if key == "open_interest" and value < 0:
            raise ValueError("Open interest cannot be negative")
        context[key] = float(value)

    quality = evaluate_data_quality(
        is_valid=valid_sources and valid_symbols and valid_timeframes,
        is_stale=age_seconds > max_age_seconds,
        is_supported=source == "okx" and latest.symbol.endswith("-USDT-SWAP"),
        source_is_mock=source.lower().startswith("mock"),
    )
    results = tuple(agent.analyze(context) for agent in build_default_agents())
    consensus = decide(results)
    if not quality.allowed:
        from atlas.agents.base import SignalSide

        from_quality = AgentResult(
            agent="data_quality",
            side=SignalSide.HOLD,
            score=0.0,
            eligible=False,
            veto=True,
            reasons=quality.reasons,
        )
        consensus = decide((*results, from_quality))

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
    )
