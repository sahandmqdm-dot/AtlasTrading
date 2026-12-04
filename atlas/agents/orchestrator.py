"""Weighted, quorum-based, veto-first specialist decision fusion."""

from __future__ import annotations

from collections.abc import Iterable
from math import isfinite

from atlas.agents.base import AgentResult, SignalSide
from atlas.agents.reason_engine import summarize_reasons
from atlas.analysis.consensus_independence import audit_consensus

WEIGHTS = {
    "market_regime": 1.2,
    "trend_analysis": 1.35,
    "technical_analysis": 1.15,
    "price_action": 1.0,
    "market_structure": 1.25,
    "support_resistance": 1.0,
    "volume_analysis": 1.0,
    "order_flow": 1.25,
    "open_interest": 1.1,
    "funding_rate": 0.9,
    "liquidation_analysis": 0.9,
    "volatility": 1.0,
    "sentiment": 0.7,
    "risk_management": 1.5,
    "portfolio_manager": 1.2,
}
MIN_DIRECTIONAL_VOTES = 2
MIN_MARGIN = 0.12
MIN_EVIDENCE_INDEPENDENCE = 0.05


def decide(results: Iterable[AgentResult]) -> AgentResult:
    items = tuple(results)
    if not items:
        return AgentResult(
            "orchestrator", SignalSide.HOLD, 0.0, False, True, ("no agent evidence available",)
        )
    names = [r.agent for r in items]
    if any(not isinstance(name, str) or not name.strip() for name in names):
        return AgentResult(
            "orchestrator",
            SignalSide.HOLD,
            0.0,
            False,
            True,
            ("agent identity invalid; evidence rejected",),
        )
    if len(names) != len(set(names)):
        return AgentResult(
            "orchestrator",
            SignalSide.HOLD,
            0.0,
            False,
            True,
            ("duplicate specialist identities; consensus rejected",),
        )
    malformed = [
        r
        for r in items
        if not isfinite(r.score)
        or r.score < 0
        or r.score > 1
        or (r.eligible and r.side == SignalSide.HOLD)
        or (r.eligible and r.side not in (SignalSide.LONG, SignalSide.SHORT))
    ]
    if malformed:
        return AgentResult(
            "orchestrator",
            SignalSide.HOLD,
            0.0,
            False,
            True,
            tuple(f"{r.agent}: malformed evidence; consensus rejected" for r in malformed),
        )

    vetoes = [r for r in items if r.veto]
    if vetoes:
        raw_reasons = tuple(f"{r.agent}: {'; '.join(r.reasons) or 'veto'}" for r in vetoes)
        reason_codes = summarize_reasons("GENERIC", "WAIT", raw_reasons)["reason_codes"]
        return AgentResult(
            "orchestrator",
            SignalSide.HOLD,
            0.0,
            False,
            True,
            tuple(f"{code}: {reason}" for code, reason in zip(reason_codes, raw_reasons)),
        )
    directional = [
        r
        for r in items
        if r.eligible and r.side in (SignalSide.LONG, SignalSide.SHORT) and r.score > 0
    ]
    longs = [r for r in directional if r.side == SignalSide.LONG]
    shorts = [r for r in directional if r.side == SignalSide.SHORT]
    long_score = sum(r.score * WEIGHTS.get(r.agent, 1.0) for r in longs)
    short_score = sum(r.score * WEIGHTS.get(r.agent, 1.0) for r in shorts)
    total = long_score + short_score
    if len(directional) < MIN_DIRECTIONAL_VOTES or total <= 0:
        return AgentResult(
            "orchestrator",
            SignalSide.HOLD,
            0.0,
            False,
            False,
            (f"insufficient directional quorum ({len(directional)}/{MIN_DIRECTIONAL_VOTES})",),
        )
    if abs(long_score - short_score) / total < MIN_MARGIN:
        return AgentResult(
            "orchestrator",
            SignalSide.HOLD,
            0.0,
            False,
            False,
            (
                "weighted evidence conflict below minimum margin",
                f"long weight {long_score:.3f}; short weight {short_score:.3f}",
            ),
        )
    side = SignalSide.LONG if long_score > short_score else SignalSide.SHORT
    supporters = longs if side == SignalSide.LONG else shorts
    independence = audit_consensus(supporters)
    dominant = long_score if side == SignalSide.LONG else short_score
    score = dominant / total
    count = len(longs) if side == SignalSide.LONG else len(shorts)
    opposing = len(shorts) if side == SignalSide.LONG else len(longs)
    return AgentResult(
        "orchestrator",
        side,
        score,
        True,
        False,
        (
            f"weighted research consensus {side.value} ({count} supporting specialists); "
            "paper simulation only",
            f"weighted directional evidence share {score:.1%}; opposing votes {opposing}",
            f"heuristic evidence independence {independence.independence_score:.1%} across {len(independence.evidence_families)} families; diagnostic only, not a statistical correlation estimate",
            "research only; not an order or guarantee",
        ),
    )
