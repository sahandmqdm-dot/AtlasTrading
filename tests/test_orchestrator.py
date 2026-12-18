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


def test_orchestrator_requires_directional_quorum():
    one = decide([AgentResult("technical_analysis", SignalSide.LONG, 0.9, True, False)])
    two = decide(
        [
            AgentResult("technical_analysis", SignalSide.LONG, 0.9, True, False),
            AgentResult("order_flow", SignalSide.LONG, 0.7, True, False),
        ]
    )
    assert one.side == SignalSide.HOLD and not one.eligible
    assert two.side == SignalSide.LONG and two.eligible


def test_orchestrator_holds_when_weighted_votes_are_too_close():
    result = decide(
        [
            AgentResult("trend_analysis", SignalSide.LONG, 0.6, True, False),
            AgentResult("market_structure", SignalSide.SHORT, 0.6, True, False),
        ]
    )
    assert result.side == SignalSide.HOLD
    assert "conflict" in result.reasons[0]


def test_orchestrator_rejects_duplicate_agent_votes():
    duplicate = AgentResult("technical_analysis", SignalSide.LONG, 0.9, True, False)
    result = decide([duplicate, duplicate])
    assert result.side == SignalSide.HOLD
    assert result.veto
    assert "duplicate" in result.reasons[0]


def test_orchestrator_rejects_nonfinite_confidence():
    result = decide(
        [
            AgentResult("technical_analysis", SignalSide.LONG, float("nan"), True, False),
            AgentResult("order_flow", SignalSide.LONG, 0.8, True, False),
        ]
    )
    assert result.side == SignalSide.HOLD
    assert result.veto
    assert "malformed" in result.reasons[0]
