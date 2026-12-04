import pytest
from atlas.ai.conflict_adjudicator import adjudicate_conflicts


def r(agent, side, confidence=0.7, evidence=None):
    return {"agent": agent, "side": side, "confidence": confidence,
            "evidence": evidence or ["market_context.trend"]}


def test_unconflicted_reports_remain_review_not_trade_authorization():
    out = adjudicate_conflicts([r("trend", "LONG"), r("structure", "LONG")])
    assert out.status == "REVIEW"
    assert out.recommendation == "HOLD"
    assert out.conflict_level == "LOW"
    assert out.execution_authorized is False


def test_opposing_direction_blocks_even_if_one_side_has_more_votes():
    out = adjudicate_conflicts([r("a", "LONG"), r("b", "LONG"), r("c", "SHORT")])
    assert out.directional_conflict
    assert out.status == "BLOCKED"
    assert out.recommendation == "HOLD"


def test_regime_conflict_blocks():
    out = adjudicate_conflicts([r("a", "LONG"), r("b", "LONG")],
                               regime_reports=["TREND", "RANGE"])
    assert out.regime_conflict and out.status == "BLOCKED"


def test_risk_veto_overrides_directional_agreement():
    out = adjudicate_conflicts([r("a", "LONG"), r("b", "LONG")], risk_veto=True)
    assert out.risk_veto and out.status == "BLOCKED"


def test_invalid_market_data_blocks():
    out = adjudicate_conflicts([r("a", "LONG"), r("b", "LONG")], data_valid=False)
    assert out.status == "BLOCKED"


def test_invalid_agent_report_is_excluded_and_blocks():
    out = adjudicate_conflicts([r("a", "LONG"), {"agent": "bad", "side": "BUY", "confidence": 0.9}])
    assert out.invalid_evidence_agents == ("bad",)
    assert out.status == "BLOCKED"


def test_duplicate_agent_input_fails_closed():
    out = adjudicate_conflicts([r("dup", "LONG"), r("dup", "SHORT")])
    assert out.status == "INVALID_INPUT" and out.recommendation == "HOLD"


def test_hold_and_unclassified_evidence_produce_caution():
    out = adjudicate_conflicts([r("a", "LONG", evidence=["market_context.price"]),
                                r("c", "LONG", evidence=["market_context.close"]),
                                r("b", "HOLD", confidence=0, evidence=[])])
    assert out.status == "CAUTION" and out.conflict_level == "MEDIUM"


def test_invalid_threshold_rejected():
    with pytest.raises(ValueError):
        adjudicate_conflicts([], minimum_directional=0)
