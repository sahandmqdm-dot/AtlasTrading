"""Regime-aware specialist diagnostics; research-only and never applied to live weights."""
from __future__ import annotations
from dataclasses import dataclass
from collections.abc import Iterable
from atlas.analysis.agent_performance import AgentObservation, AgentPerformance, _summarize


REGIMES = ("TREND", "RANGE", "HIGH_VOLATILITY", "BREAKOUT", "TRANSITION")
_ALIASES = {
    "TREND": "TREND", "STRONG_TREND": "TREND", "TRENDING_UP": "TREND",
    "TRENDING_DOWN": "TREND", "BULLISH": "TREND", "BEARISH": "TREND",
    "RANGE": "RANGE", "RANGE_OR_UNCLEAR": "RANGE", "VOLATILITY_COMPRESSION": "RANGE",
    "HIGH_VOLATILITY": "HIGH_VOLATILITY", "VOLATILITY_EXPANSION": "HIGH_VOLATILITY",
    "VOLATILE_RANGE": "HIGH_VOLATILITY", "HIGH": "HIGH_VOLATILITY",
    "BREAKOUT": "BREAKOUT", "TRANSITION": "TRANSITION", "UNKNOWN": "TRANSITION",
    "NEUTRAL": "TRANSITION",
}

@dataclass(frozen=True, slots=True)
class RegimeAdaptiveReport:
    rows: tuple[AgentPerformance, ...]
    sample_counts: tuple[tuple[str, int], ...]
    minimum_samples: int
    regimes: tuple[str, ...] = REGIMES
    weight_updates_enabled: bool = False
    scope: str = "Descriptive OOS diagnostics only; regime labels must be supplied by a causal classifier; no weights are applied."


def canonical_regime(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("regime must be a non-empty string")
    key = value.strip().upper().replace(" ", "_")
    return _ALIASES.get(key, "TRANSITION")



def evaluate_regime_adaptive_performance(observations: Iterable[AgentObservation], *, minimum_samples: int = 30) -> RegimeAdaptiveReport:
    if isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int) or minimum_samples < 1:
        raise ValueError("minimum_samples must be positive integer")
    grouped: dict[tuple[str,str], list[AgentObservation]] = {}
    seen: set[tuple[str,str]] = set()
    for obs in observations:
        if not isinstance(obs, AgentObservation):
            raise ValueError("observations must be AgentObservation records")
        canonical = canonical_regime(obs.regime)
        key=(obs.agent, obs.evaluated_at)
        if key in seen:
            raise ValueError("duplicate agent observation timestamp")
        seen.add(key)
        normalized=AgentObservation(obs.agent, obs.predicted_side, obs.realized_side, canonical, obs.evaluated_at)
        grouped.setdefault((obs.agent,canonical), []).append(normalized)
    rows=[]
    counts={regime:0 for regime in REGIMES}
    for (agent,regime),items in sorted(grouped.items()):
        counts[regime]+=len(items)
        rows.append(_summarize(f"{agent} [{regime}]", items, minimum_samples))
    return RegimeAdaptiveReport(tuple(rows), tuple((r,counts[r]) for r in REGIMES), minimum_samples)
