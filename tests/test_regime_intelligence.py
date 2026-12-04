from datetime import datetime, timezone, timedelta
import pandas as pd
import pytest
from atlas.analysis.regime_intelligence import RegimeIntelligencePipeline, evaluate_regime_report_only


def candles(n=80, step=0.25):
    close=[100+i*step for i in range(n)]
    return pd.DataFrame({"high":[x+0.4 for x in close],"low":[x-0.4 for x in close],"close":close})


def test_pipeline_advisory_report_and_candidate():
    p=RegimeIntelligencePipeline(confirmations=2)
    t=datetime(2026,1,1,tzinfo=timezone.utc)
    r=p.evaluate(candles(),t)
    assert r.advisory_only and r.no_trade_recommendation
    assert r.candidate_confirmations==1
    r2=p.evaluate(candles(),t+timedelta(minutes=1))
    assert r2.transition_accepted or r2.candidate_confirmations==2


def test_duplicate_and_old_timestamp_are_reported_without_history_update():
    p=RegimeIntelligencePipeline(confirmations=1)
    t=datetime(2026,1,1,tzinfo=timezone.utc)
    p.evaluate(candles(),t)
    before=len(p._history)
    duplicate=p.evaluate(candles(),t)
    old=p.evaluate(candles(),t-timedelta(minutes=1))
    assert any("duplicate" in w for w in duplicate.warnings)
    assert any("out-of-order" in w for w in old.warnings)
    assert len(p._history)==before


def test_stateless_report_has_no_tracker_mutation():
    p=RegimeIntelligencePipeline()
    report=evaluate_regime_report_only(candles())
    assert report["advisory_only"] is True
    assert p.tracker.current_regime=="TRANSITION"


def test_invalid_candle_data_fails_closed():
    with pytest.raises(ValueError):
        evaluate_regime_report_only(pd.DataFrame({"close":[1,2]}))
