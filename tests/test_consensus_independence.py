from atlas.agents.base import AgentResult, SignalSide
from atlas.analysis.consensus_independence import audit_consensus


def _vote(name, reasons, side=SignalSide.LONG):
    return AgentResult(name, side, 0.7, True, False, tuple(reasons))


def test_consensus_audit_detects_shared_evidence_families():
    report = audit_consensus(
        [
            _vote("a", ["EMA stack bullish"]),
            _vote("b", ["fast/slow EMA bullish"]),
            _vote("c", ["RSI oversold"]),
        ]
    )
    assert report.consensus_side == "LONG"
    assert report.directional_agents == 3
    assert "trend" in report.evidence_families
    assert report.redundant_pairs >= 1
    assert report.independence_score < 1


def test_consensus_audit_rewards_distinct_reason_families():
    report = audit_consensus(
        [
            _vote("a", ["EMA stack bullish"]),
            _vote("b", ["RSI oversold"]),
            _vote("c", ["confirmed breakout structure"]),
        ]
    )
    assert report.evidence_diversity_score > 0.9
    assert report.independence_score == 1.0
    assert report.redundant_pairs == 0


def test_consensus_audit_empty_and_tied_votes_are_safe():
    empty = audit_consensus([])
    assert empty.consensus_side == "NONE"
    assert empty.independence_score == 1.0
    tied = audit_consensus(
        [
            _vote("a", ["EMA trend"], SignalSide.LONG),
            _vote("b", ["RSI"], SignalSide.SHORT),
        ]
    )
    assert tied.consensus_side == "MIXED"
    assert tied.evidence_families == ()
