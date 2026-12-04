"""Advanced deterministic research specialists (15 roles, evidence-gated)."""

from __future__ import annotations

from math import isfinite
from typing import Any

from atlas.agents.base import AgentResult, SignalSide


def _num(ctx: dict[str, Any], key: str) -> float | None:
    value = ctx.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if isfinite(result) else None


def _signal(name: str, side: SignalSide, score: float, *reasons: str) -> AgentResult:
    # Never allow malformed/non-finite evidence to become directional confidence.
    if not isfinite(score) or side == SignalSide.HOLD:
        return _hold(name, "invalid directional score or HOLD side")
    bounded = max(0.0, min(1.0, score))
    if bounded <= 0:
        return _hold(name, "directional confidence is zero")
    return AgentResult(name, side, bounded, True, False, tuple(reasons))


def _hold(name: str, reason: str) -> AgentResult:
    return AgentResult(name, SignalSide.HOLD, 0.0, False, False, (reason,))


def _cat(name: str, value: Any, source: str) -> AgentResult:
    if not isinstance(value, str):
        return _hold(name, f"{source} evidence missing")
    value = value.strip().lower()
    if value in {"bullish", "long", "up", "uptrend"}:
        return _signal(name, SignalSide.LONG, 0.62, f"{source} bullish")
    if value in {"bearish", "short", "down", "downtrend"}:
        return _signal(name, SignalSide.SHORT, 0.62, f"{source} bearish")
    return _hold(name, f"{source} neutral")


class MarketRegimeAgent:
    name = "market_regime"

    def analyze(self, c):
        fast, slow, long = _num(c, "ema_fast"), _num(c, "ema_slow"), _num(c, "ema_long")
        strength = _num(c, "trend_strength")
        if None in (fast, slow, strength):
            return _hold(self.name, "EMA regime inputs missing")
        if not 0 <= strength <= 1:
            return _hold(self.name, "trend-strength input invalid")
        if strength < 0.25:
            return _hold(self.name, "trend regime weak / range risk")
        regime = c.get("regime_detail")
        if regime in {"range", "volatile_range"}:
            return _hold(self.name, f"regime {regime}: directional vote suppressed")
        if c.get("volatility_regime") == "high" and regime != "breakout":
            return _hold(self.name, "high volatility requires confirmed breakout")
        if fast > slow and (long is None or slow >= long):
            return _signal(
                self.name,
                SignalSide.LONG,
                min(0.85, 0.55 + strength * 0.3),
                "fast/slow EMA bullish",
                "trend-strength confirms regime",
            )
        if fast < slow and (long is None or slow <= long):
            return _signal(
                self.name,
                SignalSide.SHORT,
                min(0.85, 0.55 + strength * 0.3),
                "fast/slow EMA bearish",
                "trend-strength confirms regime",
            )
        return _hold(self.name, "multi-EMA regime conflict")


class TrendAnalysisAgent:
    name = "trend_analysis"

    def analyze(self, c):
        fast, slow, mid, long = [
            _num(c, k) for k in ("ema_fast", "ema_slow", "ema_mid", "ema_long")
        ]
        mom = _num(c, "momentum_20_pct")
        if fast is None or slow is None:
            return _hold(self.name, "trend EMA evidence missing")
        regime = c.get("regime_detail")
        if regime in {"range", "volatile_range"}:
            return _hold(self.name, f"trend vote suppressed in {regime} regime")
        if c.get("volatility_regime") == "high" and regime != "breakout":
            return _hold(self.name, "trend vote suppressed by high volatility")
        bullish = (
            fast > slow
            and (mid is None or fast > mid)
            and (long is None or slow > long)
            and (mom is None or mom > 0)
        )
        bearish = (
            fast < slow
            and (mid is None or fast < mid)
            and (long is None or slow < long)
            and (mom is None or mom < 0)
        )
        if bullish:
            return _signal(
                self.name, SignalSide.LONG, 0.78, "EMA stack bullish", "medium momentum positive"
            )
        if bearish:
            return _signal(
                self.name, SignalSide.SHORT, 0.78, "EMA stack bearish", "medium momentum negative"
            )
        return _hold(self.name, "EMA stack or momentum mixed")


class TechnicalAnalysisAgent:
    name = "technical_analysis"

    def analyze(self, c):
        rsi = _num(c, "rsi")
        bb = _num(c, "bollinger_position")
        macd = _num(c, "macd_histogram")
        if rsi is None or not 0 <= rsi <= 100:
            return _hold(self.name, "RSI missing or invalid")
        if rsi <= 30 and (bb is None or bb <= 0.25) and (macd is None or macd >= 0):
            return _signal(
                self.name,
                SignalSide.LONG,
                0.72,
                "RSI oversold",
                "Bollinger lower-zone confirmation",
                "MACD not bearish",
            )
        if rsi >= 70 and (bb is None or bb >= 0.75) and (macd is None or macd <= 0):
            return _signal(
                self.name,
                SignalSide.SHORT,
                0.72,
                "RSI overbought",
                "Bollinger upper-zone confirmation",
                "MACD not bullish",
            )
        if rsi <= 30:
            return _signal(
                self.name, SignalSide.LONG, 0.58, "RSI oversold; secondary confirmation partial"
            )
        if rsi >= 70:
            return _signal(
                self.name, SignalSide.SHORT, 0.58, "RSI overbought; secondary confirmation partial"
            )
        return _hold(self.name, "RSI mid-zone")


class PriceActionAgent:
    name = "price_action"

    def analyze(self, c):
        direction = c.get("price_action_signal")
        body = _num(c, "candle_body_ratio")
        up = _num(c, "upper_wick_ratio")
        down = _num(c, "lower_wick_ratio")
        loc = _num(c, "close_location")
        if not isinstance(direction, str):
            return _hold(self.name, "candle direction unavailable")
        ratios = (
            ("body", body),
            ("upper wick", up),
            ("lower wick", down),
            ("close location", loc),
        )
        for label, value in ratios:
            if value is not None and not 0 <= value <= 1:
                return _hold(self.name, f"{label} ratio outside [0, 1]")
        if direction.lower() == "bullish":
            if down is not None and down > 0.45 and (loc is None or loc > 0.55):
                return _signal(
                    self.name,
                    SignalSide.LONG,
                    0.75,
                    "bullish candle",
                    "long lower-wick rejection",
                    "close in upper half",
                )
            if body is not None and body > 0.6:
                return _signal(self.name, SignalSide.LONG, 0.7, "strong bullish body")
        if direction.lower() == "bearish":
            if up is not None and up > 0.45 and (loc is None or loc < 0.45):
                return _signal(
                    self.name,
                    SignalSide.SHORT,
                    0.75,
                    "bearish candle",
                    "long upper-wick rejection",
                    "close in lower half",
                )
            if body is not None and body > 0.6:
                return _signal(self.name, SignalSide.SHORT, 0.7, "strong bearish body")
        return _hold(self.name, "candle lacks decisive body or rejection")


class MarketStructureAgent:
    name = "market_structure"

    def analyze(self, c):
        up, down = c.get("breakout_up"), c.get("breakout_down")
        if up is True:
            return _signal(
                self.name, SignalSide.LONG, 0.82, "confirmed close above prior 20-candle high"
            )
        if down is True:
            return _signal(
                self.name, SignalSide.SHORT, 0.82, "confirmed close below prior 20-candle low"
            )
        return _hold(self.name, "no confirmed 20-candle structure break")


class SupportResistanceAgent:
    name = "support_resistance"

    def analyze(self, c):
        s, r, t = [
            _num(c, k)
            for k in ("support_distance_pct", "resistance_distance_pct", "sr_threshold_pct")
        ]
        t = 0.5 if t is None else t
        if s is None or r is None or t <= 0 or s < 0 or r < 0:
            return _hold(self.name, "support/resistance distances invalid or missing")
        if s <= t and r <= t:
            return _hold(self.name, "compressed between nearby support and resistance")
        if s <= t:
            return _signal(
                self.name,
                SignalSide.LONG,
                0.65,
                "price near support",
                "upside space exceeds downside proximity",
            )
        if r <= t:
            return _signal(
                self.name,
                SignalSide.SHORT,
                0.65,
                "price near resistance",
                "downside space exceeds upside proximity",
            )
        return _hold(self.name, "no nearby key level")


class VolumeAnalysisAgent:
    name = "volume_analysis"

    def analyze(self, c):
        ratio = _num(c, "volume_ratio")
        direction = c.get("volume_direction")
        if ratio is None or ratio < 0:
            return _hold(self.name, "relative volume unavailable or invalid")
        if ratio < 1.25:
            return _hold(self.name, "volume below confirmation threshold")
        if direction not in ("bullish", "bearish"):
            return _hold(self.name, "volume direction invalid")
        score = min(0.88, 0.58 + min(ratio, 4) * 0.07)
        return _signal(
            self.name,
            SignalSide.LONG if direction == "bullish" else SignalSide.SHORT,
            score,
            f"relative volume {ratio:.2f}x average",
            "volume expansion supports candle direction",
        )


class OrderFlowAgent:
    name = "order_flow"

    def analyze(self, c):
        x = _num(c, "order_flow_imbalance")
        spread = _num(c, "spread_pct")
        if x is None or not -1 <= x <= 1:
            return _hold(self.name, "order-book imbalance unavailable or invalid")
        if spread is not None and spread > 0.25:
            return _hold(self.name, "spread too wide; order-flow signal degraded")
        if x >= 0.2:
            return _signal(
                self.name,
                SignalSide.LONG,
                min(0.9, 0.58 + x * 0.25),
                "bid depth materially exceeds ask depth",
            )
        if x <= -0.2:
            return _signal(
                self.name,
                SignalSide.SHORT,
                min(0.9, 0.58 + abs(x) * 0.25),
                "ask depth materially exceeds bid depth",
            )
        return _hold(self.name, "order book imbalance inside neutral band")


class OpenInterestAgent:
    name = "open_interest"

    def analyze(self, c):
        oi, price = _num(c, "open_interest_change_pct"), _num(c, "price_change_pct")
        if oi is None or price is None:
            return _hold(
                self.name, "historical change unavailable: OI delta or price delta missing"
            )
        if oi >= 0.5 and price > 0:
            return _signal(
                self.name,
                SignalSide.LONG,
                0.76,
                "OI and price rising: participation confirms advance",
            )
        if oi >= 0.5 and price < 0:
            return _signal(
                self.name,
                SignalSide.SHORT,
                0.76,
                "OI rising while price falls: short pressure confirmed",
            )
        if oi <= -0.5:
            return _hold(self.name, "OI contraction: avoid inferring directional positioning")
        return _hold(self.name, "OI/price relationship weak or inconclusive")


class FundingRateAgent:
    name = "funding_rate"

    def analyze(self, c):
        rate = _num(c, "funding_rate")
        threshold = _num(c, "funding_threshold")
        threshold = 0.0005 if threshold is None else threshold
        if rate is None or threshold <= 0:
            return _hold(self.name, "funding unavailable or threshold invalid")
        if rate >= threshold * 2:
            return _signal(
                self.name,
                SignalSide.SHORT,
                0.75,
                "extreme positive funding: crowded-long contrarian risk",
            )
        if rate <= -threshold * 2:
            return _signal(
                self.name,
                SignalSide.LONG,
                0.75,
                "extreme negative funding: crowded-short contrarian risk",
            )
        if rate >= threshold:
            return _signal(self.name, SignalSide.SHORT, 0.62, "positive funding crowding bias")
        if rate <= -threshold:
            return _signal(self.name, SignalSide.LONG, 0.62, "negative funding crowding bias")
        return _hold(self.name, "funding neutral")


class LiquidationAnalysisAgent:
    name = "liquidation_analysis"

    def analyze(self, c):
        x = _num(c, "liquidation_imbalance")
        count = _num(c, "liquidation_count")
        if x is None or not -1 <= x <= 1:
            return _hold(self.name, "liquidation imbalance unavailable")
        if count is not None and count < 0:
            return _hold(self.name, "liquidation count invalid")
        if x >= 0.3:
            return _signal(
                self.name,
                SignalSide.LONG,
                0.68,
                "short-liquidation cascade dominates; continuation requires price confirmation",
            )
        if x <= -0.3:
            return _signal(
                self.name,
                SignalSide.SHORT,
                0.68,
                "long-liquidation cascade dominates; continuation requires price confirmation",
            )
        return _hold(self.name, "liquidation imbalance not decisive")


class VolatilityAgent:
    name = "volatility"

    def analyze(self, c):
        atr = _num(c, "atr_pct")
        maximum = _num(c, "max_atr_pct")
        maximum = 5.0 if maximum is None else maximum
        if atr is None or atr < 0 or maximum <= 0:
            return _hold(self.name, "ATR risk inputs invalid")
        if atr > maximum:
            return AgentResult(
                self.name,
                SignalSide.HOLD,
                0,
                False,
                True,
                (f"ATR {atr:.2f}% exceeds max {maximum:.2f}%",),
            )
        if atr > maximum * 0.8:
            return _hold(self.name, "volatility elevated; reduce confidence/size")
        return _hold(self.name, "volatility within normal risk band")


class SentimentAgent:
    name = "sentiment"

    def analyze(self, c):
        # Global Fear & Greed is risk context, not a symbol-specific directional
        # signal. Only an explicitly scoped symbol-level feed may vote.
        if c.get("sentiment_scope") != "symbol_specific":
            return _hold(self.name, "global sentiment is contextual only; symbol-specific feed required")
        score = _num(c, "sentiment_score")
        if score is None or not -1 <= score <= 1:
            return _hold(self.name, "validated symbol-specific sentiment feed missing")
        if score >= 0.5:
            return _signal(
                self.name,
                SignalSide.LONG,
                min(0.85, 0.58 + score * 0.2),
                "strong positive sentiment",
            )
        if score <= -0.5:
            return _signal(
                self.name,
                SignalSide.SHORT,
                min(0.85, 0.58 + abs(score) * 0.2),
                "strong negative sentiment",
            )
        return _hold(self.name, "sentiment not strong enough to act")


class RiskManagementAgent:
    name = "risk_management"

    def analyze(self, c):
        if c.get("risk_ok") is not True:
            return AgentResult(
                self.name, SignalSide.HOLD, 0, False, True, ("risk approval absent or denied",)
            )
        atr = _num(c, "atr_pct")
        max_atr = _num(c, "max_atr_pct")
        max_atr = 5.0 if max_atr is None else max_atr
        if atr is None or atr < 0:
            return AgentResult(
                self.name, SignalSide.HOLD, 0, False, True, ("ATR-based risk evidence unavailable",)
            )
        if atr > max_atr:
            return AgentResult(
                self.name, SignalSide.HOLD, 0, False, True, ("ATR risk limit exceeded",)
            )
        funding = _num(c, "funding_rate")
        if funding is not None and abs(funding) > 0.003:
            return AgentResult(
                self.name, SignalSide.HOLD, 0, False, True, ("extreme funding risk gate",)
            )
        if c.get("data_quality_allowed") is False:
            return AgentResult(
                self.name, SignalSide.HOLD, 0, False, True, ("data quality gate failed",)
            )
        return _hold(self.name, "risk filters passed; no directional bias")


class PortfolioManagerAgent:
    name = "portfolio_manager"

    def analyze(self, c):
        # This specialist evaluates concentration/exposure signals only if explicitly
        # provided as market context; it never reads wallet, equity, or balances.
        exposure = _num(c, "paper_exposure_pct")
        max_exposure = _num(c, "max_paper_exposure_pct")
        if (
            exposure is not None
            and max_exposure is not None
            and (exposure < 0 or max_exposure <= 0)
        ):
            return _hold(self.name, "paper exposure inputs invalid")
        if exposure is not None and max_exposure is not None and exposure >= max_exposure:
            return AgentResult(
                self.name, SignalSide.HOLD, 0, False, True, ("paper exposure cap reached",)
            )
        open_positions = _num(c, "paper_open_positions")
        max_positions = _num(c, "max_paper_open_positions")
        if open_positions is not None and max_positions is not None:
            if open_positions < 0 or max_positions <= 0:
                return _hold(self.name, "paper position-count inputs invalid")
            if open_positions >= max_positions:
                return AgentResult(
                    self.name,
                    SignalSide.HOLD,
                    0,
                    False,
                    True,
                    ("paper position-count limit reached",),
                )

        directional_exposure = _num(c, "paper_directional_exposure_pct")
        max_directional_exposure = _num(c, "max_paper_directional_exposure_pct")
        if directional_exposure is not None and max_directional_exposure is not None:
            if directional_exposure < 0 or max_directional_exposure <= 0:
                return _hold(self.name, "paper directional exposure inputs invalid")
            if directional_exposure >= max_directional_exposure:
                return AgentResult(
                    self.name,
                    SignalSide.HOLD,
                    0,
                    False,
                    True,
                    ("paper directional exposure cap reached",),
                )

        correlation_risk = _num(c, "paper_portfolio_correlation_risk")
        correlation_limit = _num(c, "max_paper_portfolio_correlation_risk")
        if correlation_risk is not None and correlation_limit is not None:
            if not 0 <= correlation_risk <= 1 or not 0 < correlation_limit <= 1:
                return _hold(self.name, "portfolio correlation-risk inputs invalid")
            if correlation_risk >= correlation_limit:
                return AgentResult(
                    self.name,
                    SignalSide.HOLD,
                    0,
                    False,
                    True,
                    ("portfolio correlation/concentration risk cap reached",),
                )

        return _hold(
            self.name,
            "wallet balances are isolated; paper exposure limits are separate; "
            "no account balance is read",
        )


def build_default_agents() -> tuple[Any, ...]:
    """Build all fifteen specialist analyzers in stable dashboard order."""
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
