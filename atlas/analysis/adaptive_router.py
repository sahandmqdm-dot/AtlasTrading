"""Advisory regime-to-strategy routing policy. No execution authority."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True, slots=True)
class AdaptiveRoute:
    regime: str
    route: str
    allowed_strategy_families: tuple[str, ...]
    blocked_strategy_families: tuple[str, ...]
    confidence: float
    status: str
    reasons: tuple[str, ...]
    advisory_only: bool = True



KNOWN_REGIMES = {
    "TRENDING_UP", "TRENDING_DOWN", "VOLATILITY_EXPANSION",
    "VOLATILITY_COMPRESSION", "RANGE_OR_UNCLEAR",
}



def route_market_regime(regime: str, *, confidence: float, volatility: str) -> AdaptiveRoute:
    """Return a conservative research routing suggestion, never a trade permission."""
    if not isinstance(regime, str) or regime not in KNOWN_REGIMES:
        return AdaptiveRoute(str(regime), "NO_ROUTE", (), (), 0.0, "BLOCKED", ("unknown regime; fail closed",))
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not isfinite(float(confidence)) or not 0 <= confidence <= 1:
        raise ValueError("confidence must be finite and between 0 and 1")
    if not isinstance(volatility, str) or volatility not in {"NORMAL", "ELEVATED", "HIGH"}:
        raise ValueError("volatility must be NORMAL, ELEVATED, or HIGH")
    if confidence < 0.4:
        return AdaptiveRoute(regime, "NO_ROUTE", (), ("TREND", "MEAN_REVERSION", "BREAKOUT"), float(confidence), "BLOCKED", ("regime confidence below minimum 0.40",))
    if regime == "VOLATILITY_EXPANSION" or volatility == "HIGH":
        return AdaptiveRoute(regime, "RISK_FILTER_ONLY", (), ("TREND", "MEAN_REVERSION", "BREAKOUT"), float(confidence), "CAUTION", ("high volatility prioritizes risk filtering; no strategy family routed",))
    if regime.startswith("TRENDING_"):
        return AdaptiveRoute(regime, "TREND_RESEARCH", ("TREND",), ("MEAN_REVERSION",), float(confidence), "ROUTED", ("trend specialists only; mean-reversion research suppressed",))
    if regime == "VOLATILITY_COMPRESSION":
        return AdaptiveRoute(regime, "BREAKOUT_WATCH", ("BREAKOUT",), ("MEAN_REVERSION",), float(confidence), "WATCH", ("compression is watch-only; breakout not presumed",))
    return AdaptiveRoute(regime, "RANGE_RESEARCH", ("MEAN_REVERSION",), ("TREND", "BREAKOUT"), float(confidence), "ROUTED", ("range/unclear regime permits mean-reversion research only",))
