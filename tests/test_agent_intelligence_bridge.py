from types import SimpleNamespace

import pytest

from atlas.agents.base import AgentResult, SignalSide
from atlas.analysis.agent_intelligence_bridge import build_agent_intelligence_links
from atlas.ui.neural_map import ROSTER


def _reports():
    return tuple(
        AgentResult(
            name,
            SignalSide.SHORT if index == 1 else SignalSide.LONG if index < 8 else SignalSide.HOLD,
            0.8 if index < 8 else 0.0,
            index < 8,
            index == 2,
            ("test evidence",),
        )
        for index, (name, _) in enumerate(ROSTER)
    )


def test_bridge_links_all_fifteen_reports_to_consensus_and_adjudicator():
    reports = _reports()
    adjudicator = SimpleNamespace(
        side="LONG", status="DECIDED",
        report=tuple((item.agent, item.side.value, item.score, item.reasons) for item in reports),
    )
    consensus = AgentResult("orchestrator", SignalSide.LONG, 0.75, True, False, ())
    links = build_agent_intelligence_links(reports, consensus, adjudicator)

    assert len(links) == 15
    assert len({link.agent for link in links}) == 15
    by_name = {link.agent: link for link in links}
    assert by_name["market_regime"].consensus_role == "SUPPORTS_CONSENSUS"
    assert by_name["trend_analysis"].consensus_role == "OPPOSES_CONSENSUS"
    assert by_name["technical_analysis"].consensus_role == "VETO"
    assert by_name["market_regime"].adjudicator_role == "ALIGNED_WITH_ADJUDICATOR"
    assert by_name["trend_analysis"].adjudicator_role == "CONFLICTS_WITH_ADJUDICATOR"
    assert by_name["funding_rate"].consensus_role == "NO_DIRECTIONAL_VOTE"
    assert by_name["market_regime"].weighted_influence == pytest.approx(0.96)
    assert all(link.received and link.execution_authorization == "NONE" for link in links)


def test_bridge_rejects_duplicate_and_malformed_agent_reports():
    duplicate = (AgentResult("x", SignalSide.HOLD, 0, False, False, ()),) * 2
    consensus = AgentResult("orchestrator", SignalSide.HOLD, 0, False, False, ())
    with pytest.raises(ValueError, match="duplicate"):
        build_agent_intelligence_links(duplicate, consensus, None)


def test_bridge_marks_every_agent_reviewed_even_when_adjudicator_is_inconclusive():
    reports = _reports()
    adjudicator = SimpleNamespace(
        side="HOLD", status="INCONCLUSIVE",
        report=tuple((item.agent, item.side.value, item.score, item.reasons) for item in reports),
    )
    consensus = AgentResult("orchestrator", SignalSide.HOLD, 0, False, False, ())
    links = build_agent_intelligence_links(reports, consensus, adjudicator)
    assert all(link.adjudicator_reviewed for link in links)
    assert all(link.adjudicator_role != "NOT_IN_ADJUDICATOR_REPORT" for link in links)
