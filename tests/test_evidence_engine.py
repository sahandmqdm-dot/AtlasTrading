from atlas.analysis.evidence import Evidence, aggregate_evidence

def test_independent_sources_support_but_not_overclaim():
    rows=[Evidence("trend",1,.9,.9,"price"),Evidence("momentum",1,.8,.8,"momentum"),Evidence("flow",1,.7,.8,"flow")]
    out=aggregate_evidence(rows,current_regime="trend_up",min_confidence=.2)
    assert out.direction=="LONG" and out.accepted

def test_duplicate_source_group_not_double_counted():
    rows=[Evidence("ema",1,1,1,"price"),Evidence("macd",1,1,1,"price")]
    out=aggregate_evidence(rows,current_regime="any",min_confidence=0)
    assert out.effective_evidence_count==1

def test_conflicting_evidence_holds():
    rows=[Evidence("bull",1,1,1,"a"),Evidence("bear",-1,1,1,"b")]
    out=aggregate_evidence(rows,current_regime="any")
    assert out.direction=="HOLD" and not out.accepted

def test_regime_incompatible_evidence_is_excluded():
    rows = [
        Evidence("trend", 1, 1.0, 1.0, "price", regime="trend_up"),
        Evidence("mean_reversion", -1, 1.0, 1.0, "oscillator", regime="low_activity"),
        Evidence("flow", 1, 1.0, 1.0, "flow", regime="any"),
    ]
    out = aggregate_evidence(rows, current_regime="trend_up", min_confidence=0.2)
    assert out.direction == "LONG"
    assert out.effective_evidence_count == 2


def test_invalid_source_group_is_not_counted_as_independent_evidence():
    rows = [Evidence("bad_group", 1, 1.0, 1.0, "")]
    out = aggregate_evidence(rows, current_regime="any", min_confidence=0.0)
    assert out.direction == "HOLD"
    assert out.effective_evidence_count == 0

def test_boolean_direction_and_nonfinite_quality_are_rejected():
    rows = [
        Evidence("boolean_direction", True, 1.0, 1.0, "source_a"),
        Evidence("nan_quality", 1, 1.0, float("nan"), "source_b"),
    ]
    out = aggregate_evidence(rows, current_regime="any", min_confidence=0.0)
    assert out.direction == "HOLD"
    assert out.effective_evidence_count == 0
    assert len(out.reasons) >= 2


def test_invalid_confidence_threshold_is_rejected():
    import pytest

    with pytest.raises(ValueError, match="min_confidence"):
        aggregate_evidence([], current_regime="any", min_confidence=1.5)
