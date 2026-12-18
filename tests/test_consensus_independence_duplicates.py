from atlas.agents.base import AgentResult, SignalSide
from atlas.analysis.consensus_independence import audit_consensus


def test_duplicate_agent_identity_rejects_entire_consensus_audit():
    duplicate_long = AgentResult(
        "trend_analysis", SignalSide.LONG, 0.9, True, False, ("EMA trend",)
    )
    duplicate_short = AgentResult(
        " Trend_Analysis ", SignalSide.SHORT, 0.8, True, False, ("RSI",)
    )
    independent = AgentResult(
        "sentiment", SignalSide.LONG, 0.7, True, False, ("sentiment bullish",)
    )

    report = audit_consensus((duplicate_long, duplicate_short, independent))

    assert report.status == "REJECTED_DUPLICATE_AGENT_REPORTS"
    assert report.duplicate_agents == ("Trend_Analysis",)
    assert report.directional_agents == 0
    assert report.consensus_side == "NONE"
    assert report.independence_score == 0.0
