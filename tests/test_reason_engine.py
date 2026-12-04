from atlas.agents.reason_engine import classify_reasons, summarize_reasons


def test_nds_wait_reason_is_strategy_specific():
    items = classify_reasons("NDS", "WAIT", ["MSS confirmation missing", "Entry zone not reached"])
    assert items[0].code == "NDS_MSS_CONFIRMATION"
    assert items[1].code == "NDS_ENTRY_ZONE"
    assert all(x.severity == "WAIT" for x in items)


def test_hard_block_reason_classifies_veto():
    summary = summarize_reasons("BREAKOUT", "WAIT", ["risk limit exceeded"])
    assert summary["decision_state"] == "VETO"
    assert "RISK_BLOCK" in summary["reason_codes"]


def test_support_reasons_not_wait_for_directional_candidate():
    items = classify_reasons("TREND_FOLLOWING", "LONG", ["EMA alignment bullish", "momentum positive"])
    assert all(x.severity == "SUPPORT" for x in items)
    assert items[0].code == "TREND_EMA_ALIGNMENT"


def test_empty_reasons_are_explicit():
    items = classify_reasons("GENERIC", "WAIT", [])
    assert items[0].code == "NO_REASON_RECORDED"
