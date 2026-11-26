"""Fifteen deterministic, research-only specialist agents."""

from __future__ import annotations

from typing import Any

from atlas.agents.base import AgentResult, SignalSide


def _number(context: dict[str, Any], key: str) -> float | None:
    value = context.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _directional(
    name: str,
    side: SignalSide,
    score: float,
    reason: str,
) -> AgentResult:
    return AgentResult(
        agent=name,
        side=side,
        score=max(0.0, min(1.0, score)),
        eligible=side != SignalSide.HOLD,
        veto=False,
        reasons=(reason,),
    )


def _hold(name: str, reason: str) -> AgentResult:
    return _directional(name, SignalSide.HOLD, 0.0, reason)


def _categorical(
    name: str,
    context: dict[str, Any],
    key: str,
) -> AgentResult:
    value = context.get(key)
    if not isinstance(value, str):
        return _hold(name, f"missing or invalid {key}")

    normalized = value.strip().lower()
    if normalized in {"bullish", "long", "up", "uptrend"}:
        return _directional(name, SignalSide.LONG, 0.65, f"{key} is bullish")
    if normalized in {"bearish", "short", "down", "downtrend"}:
        return _directional(name, SignalSide.SHORT, 0.65, f"{key} is bearish")
    return _hold(name, f"{key} has no directional confirmation")


class MarketRegimeAgent:
    name = "market_regime"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        regime = market_context.get("regime")
        strength = _number(market_context, "trend_strength")
        if strength is None or not isinstance(regime, str):
            return _hold(self.name, "regime or trend strength unavailable")
        if not 0.0 <= strength <= 1.0:
            return _hold(self.name, "trend strength outside valid range")
        if strength < 0.4:
            return _hold(self.name, "trend strength is insufficient")
        return _categorical(self.name, {"signal": regime}, "signal")


class TrendAnalysisAgent:
    name = "trend_analysis"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        fast = _number(market_context, "ema_fast")
        slow = _number(market_context, "ema_slow")
        if fast is None or slow is None:
            return _hold(self.name, "EMA inputs unavailable")
        if fast > slow:
            return _directional(self.name, SignalSide.LONG, 0.7, "fast EMA above slow EMA")
        if fast < slow:
            return _directional(self.name, SignalSide.SHORT, 0.7, "fast EMA below slow EMA")
        return _hold(self.name, "EMA values are equal")


class TechnicalAnalysisAgent:
    name = "technical_analysis"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        rsi = _number(market_context, "rsi")
        if rsi is None or not 0 <= rsi <= 100:
            return _hold(self.name, "RSI unavailable or invalid")
        if rsi <= 30:
            return _directional(self.name, SignalSide.LONG, 0.65, "RSI oversold")
        if rsi >= 70:
            return _directional(self.name, SignalSide.SHORT, 0.65, "RSI overbought")
        return _hold(self.name, "RSI is in neutral range")


class PriceActionAgent:
    name = "price_action"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        return _categorical(self.name, market_context, "price_action_signal")


class MarketStructureAgent:
    name = "market_structure"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        return _categorical(self.name, market_context, "market_structure")


class SupportResistanceAgent:
    name = "support_resistance"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        support = _number(market_context, "support_distance_pct")
        resistance = _number(market_context, "resistance_distance_pct")
        threshold = _number(market_context, "sr_threshold_pct")
        threshold = 0.5 if threshold is None else threshold

        if support is None or resistance is None or threshold <= 0:
            return _hold(self.name, "support/resistance distances unavailable")
        if support < 0 or resistance < 0:
            return _hold(self.name, "negative support/resistance distance")
        if support <= threshold and resistance <= threshold:
            return _hold(self.name, "price is close to both support and resistance")
        if support <= threshold:
            return _directional(self.name, SignalSide.LONG, 0.6, "price is near support")
        if resistance <= threshold:
            return _directional(self.name, SignalSide.SHORT, 0.6, "price is near resistance")
        return _hold(self.name, "price is not near a configured key level")


class VolumeAnalysisAgent:
    name = "volume_analysis"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        ratio = _number(market_context, "volume_ratio")
        direction = market_context.get("volume_direction")
        if ratio is None or ratio < 0 or not isinstance(direction, str):
            return _hold(self.name, "volume evidence unavailable")
        if ratio < 1.5:
            return _hold(self.name, "volume expansion is insufficient")
        return _categorical(self.name, {"signal": direction}, "signal")


class OrderFlowAgent:
    name = "order_flow"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        imbalance = _number(market_context, "order_flow_imbalance")
        if imbalance is None or not -1 <= imbalance <= 1:
            return _hold(self.name, "order-flow imbalance unavailable or invalid")
        if imbalance >= 0.15:
            return _directional(
                self.name,
                SignalSide.LONG,
                min(0.9, 0.55 + imbalance / 3),
                "bid-side order-book depth imbalance",
            )
        if imbalance <= -0.15:
            return _directional(
                self.name,
                SignalSide.SHORT,
                min(0.9, 0.55 + abs(imbalance) / 3),
                "ask-side order-book depth imbalance",
            )
        return _hold(self.name, "order flow is balanced")


class OpenInterestAgent:
    name = "open_interest"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        oi = _number(market_context, "open_interest_change_pct")
        price = _number(market_context, "price_change_pct")
        if oi is None or price is None:
            if _number(market_context, "open_interest") is not None:
                return _hold(
                    self.name, "current open interest available; historical change unavailable"
                )
            return _hold(self.name, "open-interest or price change unavailable")
        if oi > 0 and price > 0:
            return _directional(self.name, SignalSide.LONG, 0.65, "price and open interest rising")
        if oi > 0 and price < 0:
            return _directional(
                self.name, SignalSide.SHORT, 0.65, "price falling while open interest rises"
            )
        return _hold(self.name, "open-interest evidence is inconclusive")


class FundingRateAgent:
    name = "funding_rate"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        rate = _number(market_context, "funding_rate")
        threshold = _number(market_context, "funding_threshold")
        threshold = 0.0005 if threshold is None else threshold
        if rate is None or threshold <= 0:
            return _hold(self.name, "funding rate unavailable or threshold invalid")
        if rate <= -threshold:
            return _directional(self.name, SignalSide.LONG, 0.6, "strongly negative funding")
        if rate >= threshold:
            return _directional(self.name, SignalSide.SHORT, 0.6, "strongly positive funding")
        return _hold(self.name, "funding rate is within neutral range")


class LiquidationAnalysisAgent:
    name = "liquidation_analysis"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        imbalance = _number(market_context, "liquidation_imbalance")
        if imbalance is None or not -1 <= imbalance <= 1:
            return _hold(self.name, "liquidation imbalance unavailable or invalid")
        if imbalance >= 0.25:
            return _directional(self.name, SignalSide.LONG, 0.6, "short liquidations dominate")
        if imbalance <= -0.25:
            return _directional(self.name, SignalSide.SHORT, 0.6, "long liquidations dominate")
        return _hold(self.name, "no significant liquidation imbalance")


class VolatilityAgent:
    name = "volatility"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        atr = _number(market_context, "atr_pct")
        maximum = _number(market_context, "max_atr_pct")
        maximum = 5.0 if maximum is None else maximum
        if atr is None or atr < 0 or maximum <= 0:
            return _hold(self.name, "volatility inputs unavailable or invalid")
        if atr > maximum:
            return AgentResult(
                agent=self.name,
                side=SignalSide.HOLD,
                score=0.0,
                eligible=False,
                veto=True,
                reasons=("volatility exceeds configured risk threshold",),
            )
        return _hold(self.name, "volatility is within configured threshold")


class SentimentAgent:
    name = "sentiment"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        score = _number(market_context, "sentiment_score")
        if score is None or not -1 <= score <= 1:
            return _hold(self.name, "sentiment score unavailable or invalid")
        if score >= 0.3:
            return _directional(
                self.name, SignalSide.LONG, min(0.85, 0.55 + score / 4), "positive market sentiment"
            )
        if score <= -0.3:
            return _directional(
                self.name,
                SignalSide.SHORT,
                min(0.85, 0.55 + abs(score) / 4),
                "negative market sentiment",
            )
        return _hold(self.name, "sentiment is neutral")


class RiskManagementAgent:
    name = "risk_management"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        if market_context.get("risk_ok") is not True:
            return AgentResult(
                agent=self.name,
                side=SignalSide.HOLD,
                score=0.0,
                eligible=False,
                veto=True,
                reasons=("risk approval missing or denied",),
            )
        return _hold(self.name, "risk checks passed; this agent does not create direction")


class PortfolioManagerAgent:
    name = "portfolio_manager"

    def analyze(self, market_context: dict[str, Any]) -> AgentResult:
        # Portfolio sizing is a separate downstream paper-trading concern.
        # Never inspect wallet/account balances or veto market-direction research.
        return _hold(
            self.name,
            "wallet balances are isolated; portfolio sizing uses a separate virtual ledger",
        )


def build_default_agents() -> tuple[Any, ...]:
    """Return the complete 15-agent research roster."""
    return (
        MarketRegimeAgent(),
        TrendAnalysisAgent(),
        TechnicalAnalysisAgent(),
        PriceActionAgent(),
        MarketStructureAgent(),
        SupportResistanceAgent(),
        VolumeAnalysisAgent(),
        OrderFlowAgent(),
        OpenInterestAgent(),
        FundingRateAgent(),
        LiquidationAnalysisAgent(),
        VolatilityAgent(),
        SentimentAgent(),
        RiskManagementAgent(),
        PortfolioManagerAgent(),
    )
