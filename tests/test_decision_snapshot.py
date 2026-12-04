from datetime import UTC, datetime

from atlas.agents.base import AgentResult, SignalSide
from atlas.analysis.decision import build_decision_snapshot
from atlas.trading.models import Direction, TradeSignal


def _signal(direction=None, confidence=0.0):
    return TradeSignal(
        "BTC-USDT-SWAP",
        "15m",
        datetime.now(UTC),
        direction,
        confidence,
        100.0,
        None,
        None,
        (),
        True,
    )


def test_snapshot_separates_consensus_from_directional_signal():
    consensus = AgentResult("orchestrator", SignalSide.SHORT, 0.71, True, False)
    agents = (
        AgentResult("a", SignalSide.SHORT, 0.8, True, False),
        AgentResult("b", SignalSide.HOLD, 0.0, False, False),
        AgentResult("c", SignalSide.LONG, 0.5, True, False),
    )
    snapshot = build_decision_snapshot(
        data_allowed=True,
        risk_allowed=True,
        consensus=consensus,
        directional_signal=_signal(),
        agents=agents,
        strategy_status="NO_SETUP",
    )
    assert snapshot.data_status == "PASS"
    assert snapshot.risk_status == "PASS"
    assert snapshot.research_side == SignalSide.SHORT
    assert snapshot.research_evidence_share == 0.71
    assert snapshot.directional_side is None
    assert snapshot.alignment_status == "NO_DIRECTION"
    assert snapshot.entry_authorization == "WAIT"
    assert (snapshot.long_votes, snapshot.short_votes, snapshot.hold_votes) == (1, 1, 1)


def test_snapshot_detects_conflict_and_never_authorizes():
    consensus = AgentResult("orchestrator", SignalSide.SHORT, 0.8, True, False)
    snapshot = build_decision_snapshot(
        data_allowed=True,
        risk_allowed=True,
        consensus=consensus,
        directional_signal=_signal(Direction.LONG, 0.7),
        agents=(),
        strategy_status="READY",
    )
    assert snapshot.alignment_status == "CONFLICT"
    assert snapshot.entry_authorization == "WAIT"
    assert any("conflicts" in reason for reason in snapshot.blockers)


def test_snapshot_blocks_bad_data_and_risk():
    consensus = AgentResult("orchestrator", SignalSide.HOLD, 0.0, False, True, ("veto",))
    snapshot = build_decision_snapshot(
        data_allowed=False,
        risk_allowed=False,
        consensus=consensus,
        directional_signal=_signal(),
        agents=(),
        strategy_status="NO_SETUP",
    )
    assert snapshot.data_status == "BLOCK"
    assert snapshot.risk_status == "BLOCK"
    assert snapshot.veto_agents == ()
    assert snapshot.entry_authorization == "WAIT"


def test_ready_strategy_requires_matching_candidate_and_alignment_but_stays_wait():
    consensus = AgentResult("orchestrator", SignalSide.LONG, 0.9, True, False)
    snapshot = build_decision_snapshot(
        data_allowed=True,
        risk_allowed=True,
        consensus=consensus,
        directional_signal=_signal(Direction.LONG, 0.8),
        agents=(),
        strategy_status="READY",
        strategy_candidate="LONG",
    )
    assert snapshot.strategy_status == "READY"
    assert snapshot.alignment_status == "ALIGNED"
    assert snapshot.entry_authorization == "WAIT"
    assert any("explicit paper-entry" in blocker for blocker in snapshot.blockers)


def test_ready_strategy_without_candidate_is_blocked():
    consensus = AgentResult("orchestrator", SignalSide.LONG, 0.9, True, False)
    snapshot = build_decision_snapshot(
        data_allowed=True,
        risk_allowed=True,
        consensus=consensus,
        directional_signal=_signal(Direction.LONG, 0.8),
        agents=(),
        strategy_status="READY",
    )
    assert any("no candidate direction" in blocker for blocker in snapshot.blockers)
    assert snapshot.entry_authorization == "WAIT"


def test_intelligence_score_requires_candidate_signal_and_research_alignment():
    consensus = AgentResult("orchestrator", SignalSide.LONG, 0.9, True, False)
    snapshot = build_decision_snapshot(
        data_allowed=True,
        risk_allowed=True,
        consensus=consensus,
        directional_signal=_signal(Direction.LONG, 0.8),
        agents=(),
        strategy_status="READY",
        strategy_candidate="SHORT",
    )
    components = dict(snapshot.score_components)
    assert components["strategy"] == 0.0
    assert snapshot.intelligence_score < 100.0
    assert any("candidate conflicts" in item for item in snapshot.blockers)
    assert snapshot.entry_authorization == "WAIT"


def test_hard_gate_forces_intelligence_score_to_zero():
    consensus = AgentResult("orchestrator", SignalSide.LONG, 0.9, True, False)
    snapshot = build_decision_snapshot(
        data_allowed=False,
        risk_allowed=True,
        consensus=consensus,
        directional_signal=_signal(Direction.LONG, 0.8),
        agents=(),
        strategy_status="READY",
        strategy_candidate="LONG",
    )
    assert snapshot.intelligence_score == 0.0
    assert snapshot.entry_authorization == "WAIT"
