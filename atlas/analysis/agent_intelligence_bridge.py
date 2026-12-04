"""Auditable per-specialist telemetry from the 15-agent engine to Chief Intelligence.

This is attribution of the actual deterministic pipeline, not a second vote or
an AI-generated explanation. It never grants execution authorization.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Iterable

from atlas.agents.base import AgentResult, SignalSide
from atlas.agents.orchestrator import WEIGHTS
from atlas.analysis.specialist_feedback import specialist_evidence_family


@dataclass(frozen=True, slots=True)
class AgentIntelligenceLink:
    agent: str
    evidence_family: str
    received: bool
    side: str
    score: float
    eligible: bool
    veto: bool
    consensus_weight: float
    weighted_influence: float
    consensus_role: str
    adjudicator_reviewed: bool
    adjudicator_role: str
    execution_authorization: str = "NONE"


def build_agent_intelligence_links(
    results: Iterable[AgentResult],
    consensus: AgentResult,
    adjudicator: object | None,
) -> tuple[AgentIntelligenceLink, ...]:
    """Attribute every roster report to consensus and independent adjudication."""
    items = tuple(results)
    names = [item.agent for item in items if isinstance(item, AgentResult)]
    if len(names) != len(items) or len(names) != len(set(names)):
        raise ValueError("Agent-to-chief bridge rejects malformed or duplicate reports")

    final_side = str(getattr(adjudicator, "side", "HOLD"))
    adjudicator_status = str(getattr(adjudicator, "status", "NOT_EVALUATED"))
    reviewed_names = {
        row[0] for row in getattr(adjudicator, "report", ())
        if isinstance(row, (tuple, list)) and row and isinstance(row[0], str)
    }
    consensus_side = consensus.side.value
    links: list[AgentIntelligenceLink] = []
    for item in items:
        family = specialist_evidence_family(item.agent)
        weight = float(WEIGHTS.get(item.agent, 1.0))
        influence = (
            float(item.score) * weight
            if item.eligible and not item.veto
            and item.side in (SignalSide.LONG, SignalSide.SHORT)
            else 0.0
        )
        if item.veto:
            role = "VETO"
        elif not item.eligible or item.side == SignalSide.HOLD:
            role = "NO_DIRECTIONAL_VOTE"
        elif consensus_side == SignalSide.HOLD.value:
            role = "CONSENSUS_BLOCKED"
        elif item.side.value == consensus_side:
            role = "SUPPORTS_CONSENSUS"
        else:
            role = "OPPOSES_CONSENSUS"

        if item.agent not in reviewed_names:
            adjudicator_role = "NOT_IN_ADJUDICATOR_REPORT"
        elif adjudicator_status != "DECIDED":
            adjudicator_role = "REVIEWED_NO_DECISION"
        elif item.side.value == final_side and item.eligible and not item.veto:
            adjudicator_role = "ALIGNED_WITH_ADJUDICATOR"
        elif item.side in (SignalSide.LONG, SignalSide.SHORT) and item.eligible:
            adjudicator_role = "CONFLICTS_WITH_ADJUDICATOR"
        else:
            adjudicator_role = "NEUTRAL_OR_GATING_EVIDENCE"

        links.append(AgentIntelligenceLink(
            agent=item.agent,
            evidence_family=family,
            received=True,
            side=item.side.value,
            score=round(float(item.score), 6),
            eligible=item.eligible,
            veto=item.veto,
            consensus_weight=weight,
            weighted_influence=round(influence, 6),
            consensus_role=role,
            adjudicator_reviewed=item.agent in reviewed_names,
            adjudicator_role=adjudicator_role,
        ))
    return tuple(links)


def serialize_agent_intelligence_links(
    links: Iterable[AgentIntelligenceLink],
) -> tuple[dict[str, object], ...]:
    """Return immutable, JSON-safe telemetry rows for UI and audit storage."""
    return tuple(asdict(item) for item in links)
