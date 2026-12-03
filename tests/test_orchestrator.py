from atlas.agents.base import AgentResult, SignalSide
from atlas.agents.orchestrator import decide


def test_empty_evidence_returns_hold():
    result = decide([])
    assert result.side == SignalSide.HOLD
    assert result.eligible is False


def test_veto_overrides_directional_consensus():
    result = decide(
        [
            AgentResult("technical", SignalSide.LONG, 0.9, True, False),
            AgentResult("risk", SignalSide.HOLD, 0.0, False, True, ("risk limit exceeded",)),
        ]
    )
    assert result.side == SignalSide.HOLD
    assert result.veto is True
    assert any("risk limit exceeded" in reason for reason in result.reasons)


def test_directional_consensus_is_research_only():
    result = decide(
        [
            AgentResult("technical", SignalSide.LONG, 0.8, True, False),
            AgentResult("order_flow", SignalSide.LONG, 0.6, True, False),
            AgentResult("sentiment", SignalSide.SHORT, 0.2, True, False),
        ]
    )
    assert result.side == SignalSide.LONG
    assert result.eligible is True
    assert "paper simulation" in result.reasons[0]

from atlas.agents.base import AgentResult, SignalSide
from atlas.agents.orchestrator import decide


def test_correlated_agents_do_not_multiply_family_weight():
    one = decide([AgentResult("trend_analysis", SignalSide.LONG, .8, True, False)])
    two = decide([
        AgentResult("trend_analysis", SignalSide.LONG, .8, True, False),
        AgentResult("market_regime", SignalSide.LONG, .8, True, False),
    ])
    assert one.side == two.side == SignalSide.LONG
    assert one.score == two.score


def test_conflicting_agents_inside_family_net_against_each_other():
    result = decide([
        AgentResult("trend_analysis", SignalSide.LONG, .8, True, False),
        AgentResult("market_regime", SignalSide.SHORT, .8, True, False),
    ])
    assert result.side == SignalSide.HOLD


def test_independent_families_can_confirm_direction():
    result = decide([
        AgentResult("trend_analysis", SignalSide.LONG, .7, True, False),
        AgentResult("order_flow", SignalSide.LONG, .6, True, False),
        AgentResult("sentiment", SignalSide.SHORT, .1, True, False),
    ])
    assert result.side == SignalSide.LONG
    assert any("trend:LONG" in item for item in result.reasons)
