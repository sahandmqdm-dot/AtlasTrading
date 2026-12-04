"""One normalized, non-authorizing decision view for each market scan."""

from __future__ import annotations

from dataclasses import dataclass

from atlas.agents.base import AgentResult, SignalSide
from atlas.trading.models import Direction, TradeSignal


@dataclass(frozen=True, slots=True)
class DecisionSnapshot:
    data_status: str
    research_side: SignalSide
    research_evidence_share: float
    directional_side: Direction | None
    directional_confidence: float
    strategy_status: str
    alignment_status: str
    risk_status: str
    entry_authorization: str
    long_votes: int
    short_votes: int
    hold_votes: int
    veto_agents: tuple[str, ...]
    blockers: tuple[str, ...]
    intelligence_score: float
    score_components: tuple[tuple[str, float], ...]


def build_decision_snapshot(
    *,
    data_allowed: bool,
    risk_allowed: bool,
    consensus: AgentResult,
    directional_signal: TradeSignal,
    agents: tuple[AgentResult, ...],
    strategy_status: str = "NOT_EVALUATED",
    strategy_candidate: str | None = None,
) -> DecisionSnapshot:
    """Normalize independent research, signal and safety dimensions.

    This object intentionally never authorizes an order. Execution authorization
    remains a separate, explicit user-confirmed safety workflow.
    """
    long_votes = sum(r.side == SignalSide.LONG and r.eligible for r in agents)
    short_votes = sum(r.side == SignalSide.SHORT and r.eligible for r in agents)
    hold_votes = sum(r.side == SignalSide.HOLD for r in agents)
    veto_agents = tuple(r.agent for r in agents if r.veto)
    data_status = "PASS" if data_allowed else "BLOCK"
    risk_status = "PASS" if risk_allowed else "BLOCK"
    signal_side = directional_signal.direction
    if signal_side is None:
        alignment = "NO_DIRECTION"
    elif consensus.side == SignalSide.HOLD:
        alignment = "NO_RESEARCH_DIRECTION"
    elif consensus.side.value == signal_side.value:
        alignment = "ALIGNED"
    else:
        alignment = "CONFLICT"

    blockers: list[str] = []
    if not data_allowed:
        blockers.append("market data gate blocked")
    if not risk_allowed:
        blockers.append("price-based risk gate blocked")
    if consensus.veto:
        blockers.extend(consensus.reasons)
    if signal_side is None:
        blockers.append("directional engine has no entry signal")
    if alignment == "CONFLICT":
        blockers.append("research consensus conflicts with directional engine")
    if strategy_status != "READY":
        blockers.append(f"strategy status: {strategy_status}")
    elif strategy_candidate is None:
        blockers.append("ready strategy has no candidate direction")
    elif signal_side is not None and strategy_candidate != signal_side.value:
        blockers.append("strategy candidate conflicts with directional engine")
    if alignment != "ALIGNED":
        blockers.append(f"research alignment: {alignment}")
    if not blockers:
        blockers.append("research state only; explicit paper-entry workflow required")

    # Explainable 0-100 research-readiness score, never an entry authorization.
    # Hard gates (data/risk/veto) force the aggregate to zero.
    components = (
        ("research", max(0.0, min(100.0, consensus.score * 100.0))),
        ("directional", max(0.0, min(100.0, directional_signal.confidence * 100.0))),
        (
            "strategy",
            100.0
            if (
                strategy_status == "READY"
                and strategy_candidate is not None
                and signal_side is not None
                and strategy_candidate == signal_side.value
                and alignment == "ALIGNED"
            )
            else 0.0,
        ),
        ("alignment", 100.0 if alignment == "ALIGNED" else 0.0),
    )
    raw_score = sum(value * 0.25 for _, value in components)
    hard_block = not data_allowed or not risk_allowed or consensus.veto
    intelligence_score = 0.0 if hard_block else raw_score

    return DecisionSnapshot(
        data_status=data_status,
        research_side=consensus.side,
        research_evidence_share=consensus.score,
        directional_side=signal_side,
        directional_confidence=directional_signal.confidence,
        strategy_status=strategy_status,
        alignment_status=alignment,
        risk_status=risk_status,
        entry_authorization="WAIT",
        long_votes=long_votes,
        short_votes=short_votes,
        hold_votes=hold_votes,
        veto_agents=veto_agents,
        blockers=tuple(blockers),
        intelligence_score=round(intelligence_score, 2),
        score_components=components,
    )
