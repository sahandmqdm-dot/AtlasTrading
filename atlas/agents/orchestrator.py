"""Veto-first, evidence-family-aware consensus for research signals."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from atlas.agents.base import AgentResult, SignalSide


# One directional vote per evidence family prevents correlated specialists from
# multiplying the influence of the same underlying observation.
_AGENT_FAMILIES = {
    "market_regime": "trend",
    "trend_analysis": "trend",
    "technical_analysis": "oscillator",
    "price_action": "price_action",
    "market_structure": "structure",
    "support_resistance": "structure",
    "volume_analysis": "volume_flow",
    "order_flow": "volume_flow",
    "open_interest": "derivatives",
    "funding_rate": "derivatives",
    "liquidation_analysis": "derivatives",
    "sentiment": "sentiment",
}


def decide(results: Iterable[AgentResult]) -> AgentResult:
    items = tuple(results)
    if not items:
        return AgentResult(
            agent="orchestrator", side=SignalSide.HOLD, score=0.0,
            eligible=False, veto=True, reasons=("no agent evidence available",),
        )

    vetoes = [r for r in items if r.veto]
    if vetoes:
        return AgentResult(
            agent="orchestrator", side=SignalSide.HOLD, score=0.0,
            eligible=False, veto=True,
            reasons=tuple(f"{r.agent}: {'; '.join(r.reasons) or 'veto'}" for r in vetoes),
        )

    grouped: dict[str, list[AgentResult]] = defaultdict(list)
    for result in items:
        if result.eligible and result.side != SignalSide.HOLD:
            family = _AGENT_FAMILIES.get(result.agent, f"unclassified:{result.agent}")
            grouped[family].append(result)

    family_votes: list[tuple[str, float]] = []
    for family, members in sorted(grouped.items()):
        # Signed mean: repeated same-family agents do not increase family weight.
        signed = sum(
            result.score if result.side == SignalSide.LONG else -result.score
            for result in members
        ) / len(members)
        if signed:
            family_votes.append((family, signed))

    long_score = sum(score for _, score in family_votes if score > 0)
    short_score = sum(-score for _, score in family_votes if score < 0)
    total = long_score + short_score
    if total <= 0 or long_score == short_score:
        side, score = SignalSide.HOLD, 0.0
    elif long_score > short_score:
        side, score = SignalSide.LONG, long_score / total
    else:
        side, score = SignalSide.SHORT, short_score / total

    family_summary = tuple(
        f"{family}:{'LONG' if signed > 0 else 'SHORT'}({abs(signed):.3f})"
        for family, signed in family_votes
    )
    reasons = ("family-normalized research consensus only; paper simulation requires separate validation",) + family_summary
    return AgentResult(
        agent="orchestrator", side=side, score=score,
        eligible=side != SignalSide.HOLD, veto=False, reasons=reasons,
    )
