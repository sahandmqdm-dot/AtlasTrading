import pytest

from atlas.agents.base import AgentResult, SignalSide
from atlas.analysis.early_warning import audit_early_warning


def vote(name, side, score=0.7, eligible=True, veto=False):
    return AgentResult(name, SignalSide(side), score, eligible, veto, ("test",))


def test_detects_conflict_fragile_consensus_and_low_participation():
    report = audit_early_warning([vote("a", "LONG"), vote("b", "LONG"), vote("c", "SHORT")])
    assert report.long_votes == 2 and report.short_votes == 1
    assert report.participation_rate == 0.2
    assert report.directional_conflict == pytest.approx(round(1 / 3, 4))
    assert report.conflict_index == pytest.approx(round(2 / 3, 4))
    assert report.dominant_side == "LONG" and report.dominant_share == pytest.approx(
        round(2 / 3, 4)
    )
    assert report.severity == "CRITICAL"
    assert any("conflict" in a.lower() for a in report.alerts)


def test_detects_prior_weakening_regime_and_timeframe_conflict():
    prior = [vote("a", "LONG"), vote("b", "LONG"), vote("c", "LONG"), vote("d", "LONG")]
    current = [vote("a", "LONG"), vote("b", "SHORT")]
    report = audit_early_warning(
        current,
        expected_specialists=2,
        prior_results=prior,
        current_regime="range",
        prior_regime="trend",
        timeframe_sides={"5m": "LONG", "1h": "SHORT"},
    )
    assert report.confidence_weakening
    assert report.regime_changed and report.timeframe_conflict
    assert report.severity == "CRITICAL"


def test_no_direction_and_healthy_report():
    report = audit_early_warning([vote("a", "HOLD", 0, False)], expected_specialists=1)
    assert report.dominant_side == "NONE"
    assert report.severity == "CRITICAL"


def test_invalid_inputs_rejected():
    with pytest.raises(ValueError):
        audit_early_warning([], expected_specialists=0)
    with pytest.raises(ValueError):
        audit_early_warning([vote("x", "LONG"), vote("x", "SHORT")])
    with pytest.raises(ValueError):
        audit_early_warning([vote("x", "LONG", float("nan"))])


def test_conflict_index_boundaries():
    unanimous = audit_early_warning([vote("a", "LONG"), vote("b", "LONG")], expected_specialists=2)
    split = audit_early_warning([vote("a", "LONG"), vote("b", "SHORT")], expected_specialists=2)
    none = audit_early_warning([vote("a", "HOLD", 0, False)], expected_specialists=1)
    assert unanimous.conflict_index == 0.0
    assert split.conflict_index == 1.0
    assert none.conflict_index == 0.0
