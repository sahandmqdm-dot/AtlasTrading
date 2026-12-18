from atlas.agents.base import AgentResult, SignalSide
from atlas.analysis.final_adjudicator import adjudicate


def agent(name, side, score=0.7, eligible=True, veto=False):
    return AgentResult(name, SignalSide(side), score, eligible, veto, (f"{name} report",))


def bullish_context():
    return {
        "ema_fast": 105,
        "ema_slow": 100,
        "momentum_20_pct": 2.0,
        "macd_histogram": 1.0,
        "breakout_up": True,
        "breakout_down": False,
        "price_action_signal": "bullish",
        "market_structure": "bullish",
        "volume_direction": "bullish",
        "volume_confirmation": True,
    }


def test_independent_adjudicator_uses_evidence_families_and_context():
    reports = (
        agent("market_regime", "LONG"),
        agent("trend_analysis", "LONG"),
        agent("technical_analysis", "LONG"),
        agent("price_action", "LONG"),
        agent("market_structure", "LONG"),
        agent("support_resistance", "LONG"),
        agent("volume_analysis", "LONG"),
        agent("order_flow", "LONG"),
        agent("open_interest", "LONG"),
        agent("funding_rate", "LONG"),
        agent("liquidation_analysis", "LONG"),
        agent("volatility", "LONG"),
        agent("sentiment", "LONG"),
        agent("risk_management", "HOLD", 0, False),
        agent("portfolio_manager", "HOLD", 0, False),
    )
    final = adjudicate(reports, bullish_context())
    assert final.side == "LONG"
    assert final.status == "DECIDED"
    assert len(final.report) == 15
    assert any("EMA alignment supports LONG" in item for item in final.evidence_for)


def test_independent_brain_requires_multiple_families_and_context():
    reports = (agent("trend_analysis", "LONG"), agent("market_regime", "LONG"))
    final = adjudicate(reports, {})
    assert final.side == "HOLD"
    assert final.status == "INCONCLUSIVE"


def test_veto_blocks_final_direction_even_if_reports_bullish():
    reports = (agent("trend_analysis", "LONG"), agent("risk_management", "HOLD", 0, False, True))
    final = adjudicate(reports, bullish_context())
    assert final.side == "HOLD"
    assert final.status == "VETO"


def test_malformed_and_duplicate_reports_rejected():
    reports = (agent("trend_analysis", "LONG"), agent("trend_analysis", "SHORT"))
    assert adjudicate(reports, bullish_context()).status == "REJECTED"


def test_adjudicator_rejects_nonfinite_boolean_and_ineligible_directional_reports():
    import math

    invalid = (
        agent("trend_analysis", "LONG", math.nan),
        agent("trend_analysis", "LONG", True),
        agent("trend_analysis", "HOLD", 0.0, True),
    )
    for report in invalid:
        result = adjudicate((report,), bullish_context())
        assert result.side == "HOLD"
        assert result.status == "REJECTED"


def test_adjudicator_rejects_invalid_side_and_malformed_context():
    malformed = AgentResult("trend_analysis", "LONG", 0.7, True, False, ())
    assert adjudicate((malformed,), bullish_context()).status == "REJECTED"
    assert adjudicate((), None).status == "REJECTED"


def test_adjudicator_ignores_malformed_market_facts_instead_of_crashing():
    result = adjudicate(
        (agent("trend_analysis", "LONG"), agent("market_regime", "LONG")),
        {
            "ema_fast": "not-a-number",
            "ema_slow": None,
            "momentum_20_pct": float("nan"),
            "macd_histogram": True,
            "breakout_up": "true",
            "breakout_down": 1,
            "price_action_signal": [],
            "market_structure": {},
            "volume_direction": "bullish",
            "volume_confirmation": 1,
        },
    )
    assert result.side == "HOLD"
    assert result.status == "INCONCLUSIVE"

def test_adjudicator_rejects_casefolded_duplicate_agent_identity():
    reports = (
        agent("trend_analysis", "LONG"),
        agent(" TREND_ANALYSIS ", "LONG"),
    )
    final = adjudicate(reports, bullish_context())
    assert final.side == "HOLD"
    assert final.status == "REJECTED"
    assert "Duplicate specialist reports." in final.reasoning
