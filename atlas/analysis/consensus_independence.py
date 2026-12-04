"""Heuristic consensus independence diagnostics; research-only."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from atlas.agents.base import AgentResult, SignalSide


@dataclass(frozen=True, slots=True)
class ConsensusIndependenceReport:
    directional_agents: int
    long_agents: int
    short_agents: int
    consensus_side: str
    evidence_families: tuple[str, ...]
    evidence_diversity_score: float
    independence_score: float
    redundant_pairs: int
    methodology: str = "Agent-role plus reason-text family mapping; heuristic only, not statistical correlation or true independence."


def _family(reason: str) -> str:
    text = reason.lower()
    categories = {
        "trend": ("ema", "trend", "momentum", "regime"),
        "structure": ("structure", "breakout", "swing", "support", "resistance"),
        "price_action": ("candle", "wick", "body", "close location"),
        "oscillator": ("rsi", "macd", "bollinger", "overbought", "oversold"),
        "volume_flow": ("volume", "order flow", "flow", "liquidity"),
        "derivatives": ("funding", "open interest", "liquidation"),
        "sentiment": ("sentiment", "social", "news"),
        "risk": ("risk", "portfolio", "volatility"),
    }
    matches = [name for name, keywords in categories.items() if any(k in text for k in keywords)]
    return matches[0] if matches else "unclassified"


_AGENT_FAMILY = {
    "market_regime": "trend", "trend_analysis": "trend", "volatility": "risk",
    "technical_analysis": "oscillator", "price_action": "price_action",
    "market_structure": "structure", "support_resistance": "structure",
    "volume_analysis": "volume_flow", "order_flow": "volume_flow",
    "open_interest": "derivatives", "funding_rate": "derivatives",
    "liquidation_analysis": "derivatives", "sentiment": "sentiment",
    "risk_management": "risk", "portfolio_manager": "risk",
}


def audit_consensus(results: Iterable[AgentResult]) -> ConsensusIndependenceReport:
    items = tuple(results)
    # Fail closed for malformed records rather than silently treating bad scores as votes.
    if any(not isinstance(r, AgentResult) or not isinstance(r.agent, str)
           or not r.agent.strip() or not isinstance(r.side, SignalSide)
           or isinstance(r.score, bool) or not isinstance(r.score, (int, float))
           or not 0 <= r.score <= 1 or not isinstance(r.eligible, bool)
           or not isinstance(r.veto, bool) or not isinstance(r.reasons, tuple)
           or any(not isinstance(reason, str) for reason in r.reasons)
           for r in items):
        items = ()
    if len({r.agent for r in items}) != len(items):
        items = ()
    directional = tuple(
        r
        for r in items
        if r.eligible
        and not r.veto
        and r.score > 0
        and r.side in (SignalSide.LONG, SignalSide.SHORT)
    )
    longs = tuple(r for r in directional if r.side == SignalSide.LONG)
    shorts = tuple(r for r in directional if r.side == SignalSide.SHORT)
    if len(longs) > len(shorts):
        side, supporters = "LONG", longs
    elif len(shorts) > len(longs):
        side, supporters = "SHORT", shorts
    else:
        side, supporters = ("MIXED" if directional else "NONE"), ()
    families_by_agent = {
        r.agent: tuple(sorted({_AGENT_FAMILY[r.agent]} if r.agent in _AGENT_FAMILY
                              else {_family(reason) for reason in r.reasons}))
        for r in supporters
    }
    families = tuple(sorted({f for fs in families_by_agent.values() for f in fs}))
    total_family_mentions = sum(len(fs) for fs in families_by_agent.values())
    diversity = len(families) / max(1, total_family_mentions)
    pairs = 0
    names = list(families_by_agent)
    for i, first in enumerate(names):
        for second in names[i + 1 :]:
            if set(families_by_agent[first]) & set(families_by_agent[second]):
                pairs += 1
    pair_total = len(names) * (len(names) - 1) / 2
    independence = 1.0 if pair_total == 0 else max(0.0, 1.0 - pairs / pair_total)
    return ConsensusIndependenceReport(
        len(directional),
        len(longs),
        len(shorts),
        side,
        families,
        round(diversity, 4),
        round(independence, 4),
        pairs,
    )


@dataclass(frozen=True, slots=True)
class ConsensusStabilityReport:
    total_bars: int
    directional_bars: int
    side_switches: int
    switch_rate: float
    longest_directional_streak: int
    recent_window: int
    recent_directional_bars: int
    recent_dominant_side: str
    recent_stability_score: float
    scope: str = "Historical consensus persistence diagnostic; not a predictive probability."


def audit_consensus_stability(
    sides: Iterable[str], *, recent_window: int = 20
) -> ConsensusStabilityReport:
    """Measure side-switch frequency and directional persistence in a consensus sequence."""
    if isinstance(recent_window, bool) or not isinstance(recent_window, int) or recent_window < 1:
        raise ValueError("recent_window must be a positive integer")
    values = tuple(sides)
    if any(side not in {"LONG", "SHORT", "HOLD"} for side in values):
        raise ValueError("sides must contain only LONG, SHORT, or HOLD")
    directional = tuple(side for side in values if side in {"LONG", "SHORT"})
    switches = sum(a != b for a, b in zip(directional, directional[1:], strict=False))
    switch_rate = switches / max(1, len(directional) - 1)
    streak = longest = 0
    previous = None
    for side in values:
        if side in {"LONG", "SHORT"} and side == previous:
            streak += 1
        elif side in {"LONG", "SHORT"}:
            streak = 1
        else:
            streak = 0
        longest = max(longest, streak)
        previous = side
    recent = tuple(side for side in values[-recent_window:] if side in {"LONG", "SHORT"})
    counts = {side: recent.count(side) for side in ("LONG", "SHORT")}
    dominant = (
        max(counts, key=counts.get)
        if recent and counts["LONG"] != counts["SHORT"]
        else ("MIXED" if recent else "NONE")
    )
    stability = max(counts.values()) / len(recent) if recent else 0.0
    return ConsensusStabilityReport(
        len(values),
        len(directional),
        switches,
        round(switch_rate, 4),
        longest,
        recent_window,
        len(recent),
        dominant,
        round(stability, 4),
    )
