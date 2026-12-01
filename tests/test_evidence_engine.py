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
