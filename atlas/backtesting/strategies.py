from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class StrategySide(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"
    HOLD = "HOLD"


@dataclass(frozen=True, slots=True)
class StrategySignal:
    strategy: str
    side: StrategySide
    confidence: float
    reasons: tuple[str, ...]
    regime: str


def _valid_num(ctx: dict[str, Any], key: str) -> float | None:
    value = ctx.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def trend_strategy(ctx: dict[str, Any]) -> StrategySignal:
    regime = str(ctx.get("regime_detail", "unknown"))
    strength, m5, m20 = (
        _valid_num(ctx, k) for k in ("trend_strength", "momentum_5_pct", "momentum_20_pct")
    )
    fast, slow, price = (_valid_num(ctx, k) for k in ("ema_fast", "ema_slow", "price"))
    if None in (strength, m5, m20, fast, slow, price) or strength < 0.30:
        return StrategySignal(
            "trend", StrategySide.HOLD, 0, ("trend evidence weak/incomplete",), regime
        )
    if fast > slow and m5 > 0 and m20 > 0 and price > fast:
        return StrategySignal(
            "trend",
            StrategySide.LONG,
            min(0.90, 0.60 + strength * 0.25),
            ("EMA alignment", "short/medium momentum agree"),
            regime,
        )
    if fast < slow and m5 < 0 and m20 < 0 and price < fast:
        return StrategySignal(
            "trend",
            StrategySide.SHORT,
            min(0.90, 0.60 + strength * 0.25),
            ("EMA alignment", "short/medium momentum agree"),
            regime,
        )
    return StrategySignal("trend", StrategySide.HOLD, 0, ("trend signals conflict",), regime)


def breakout_strategy(ctx: dict[str, Any]) -> StrategySignal:
    regime = str(ctx.get("regime_detail", "unknown"))
    vol_confirm = ctx.get("volume_confirmation") is True
    up, down = ctx.get("breakout_up") is True, ctx.get("breakout_down") is True
    if up and vol_confirm:
        return StrategySignal(
            "breakout",
            StrategySide.LONG,
            0.78,
            ("close beyond prior 20-candle high", "volume confirmation"),
            regime,
        )
    if down and vol_confirm:
        return StrategySignal(
            "breakout",
            StrategySide.SHORT,
            0.78,
            ("close beyond prior 20-candle low", "volume confirmation"),
            regime,
        )
    return StrategySignal(
        "breakout", StrategySide.HOLD, 0, ("no confirmed volume-backed breakout",), regime
    )


def mean_reversion_strategy(ctx: dict[str, Any]) -> StrategySignal:
    regime = str(ctx.get("regime_detail", "unknown"))
    rsi, bb, macd = (_valid_num(ctx, k) for k in ("rsi", "bollinger_position", "macd_histogram"))
    if None in (rsi, bb, macd):
        return StrategySignal(
            "mean_reversion", StrategySide.HOLD, 0, ("mean-reversion data missing",), regime
        )
    if regime in ("strong_trend", "trend_transition"):
        return StrategySignal(
            "mean_reversion",
            StrategySide.HOLD,
            0,
            ("mean reversion disabled in trending/transition regime",),
            regime,
        )
    if rsi <= 25 and bb <= 0.10 and macd >= 0:
        return StrategySignal(
            "mean_reversion",
            StrategySide.LONG,
            0.72,
            ("extreme oversold", "lower band", "momentum stabilizing"),
            regime,
        )
    if rsi >= 75 and bb >= 0.90 and macd <= 0:
        return StrategySignal(
            "mean_reversion",
            StrategySide.SHORT,
            0.72,
            ("extreme overbought", "upper band", "momentum stabilizing"),
            regime,
        )
    return StrategySignal(
        "mean_reversion", StrategySide.HOLD, 0, ("no extreme confirmed deviation",), regime
    )


def momentum_strategy(ctx: dict[str, Any]) -> StrategySignal:
    regime = str(ctx.get("regime_detail", "unknown"))
    m5, m20, macd, vol = (
        _valid_num(ctx, k)
        for k in ("momentum_5_pct", "momentum_20_pct", "macd_histogram", "volume_ratio")
    )
    if None in (m5, m20, macd, vol) or vol < 1.2:
        return StrategySignal(
            "momentum", StrategySide.HOLD, 0, ("momentum or volume evidence insufficient",), regime
        )
    if m5 > 0 and m20 > 0 and macd > 0:
        return StrategySignal(
            "momentum",
            StrategySide.LONG,
            0.70,
            ("momentum horizons align", "volume expansion"),
            regime,
        )
    if m5 < 0 and m20 < 0 and macd < 0:
        return StrategySignal(
            "momentum",
            StrategySide.SHORT,
            0.70,
            ("momentum horizons align", "volume expansion"),
            regime,
        )
    return StrategySignal("momentum", StrategySide.HOLD, 0, ("momentum conflict",), regime)


def evaluate_strategy_suite(ctx: dict[str, Any]) -> tuple[StrategySignal, ...]:
    """Evaluate strategies independently; this module never places orders."""
    return (
        trend_strategy(ctx),
        breakout_strategy(ctx),
        mean_reversion_strategy(ctx),
        momentum_strategy(ctx),
    )
