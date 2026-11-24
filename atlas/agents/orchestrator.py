"""Veto-first consensus orchestrator for research signals."""

from __future__ import annotations

from collections.abc import Iterable

from atlas.agents.base import AgentResult, SignalSide


def decide(results: Iterable[AgentResult]) -> AgentResult:
    items = tuple(results)
    if not items:
        return AgentResult(
            agent="orchestrator",
            side=SignalSide.HOLD,
            score=0.0,
            eligible=False,
            veto=True,
            reasons=("no agent evidence available",),
        )

    vetoes = [r for r in items if r.veto]
    if vetoes:
        return AgentResult(
            agent="orchestrator",
            side=SignalSide.HOLD,
            score=0.0,
            eligible=False,
            veto=True,
            reasons=tuple(f"{r.agent}: {'; '.join(r.reasons) or 'veto'}" for r in vetoes),
        )

    eligible = [r for r in items if r.eligible and r.side != SignalSide.HOLD]
    if not eligible:
        return AgentResult(
            agent="orchestrator",
            side=SignalSide.HOLD,
            score=0.0,
            eligible=False,
            veto=False,
            reasons=("no eligible directional evidence",),
        )

    long_score = sum(r.score for r in eligible if r.side == SignalSide.LONG)
    short_score = sum(r.score for r in eligible if r.side == SignalSide.SHORT)
    total = long_score + short_score
    if total <= 0 or long_score == short_score:
        side = SignalSide.HOLD
        score = 0.0
    elif long_score > short_score:
        side = SignalSide.LONG
        score = long_score / total
    else:
        side = SignalSide.SHORT
        score = short_score / total

    return AgentResult(
        agent="orchestrator",
        side=side,
        score=score,
        eligible=side != SignalSide.HOLD,
        veto=False,
        reasons=("research consensus only; paper simulation requires separate validation",),
    )
