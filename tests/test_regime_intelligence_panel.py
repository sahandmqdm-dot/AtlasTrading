from unittest.mock import MagicMock
from atlas.ui.regime_intelligence_panel import render_regime_intelligence_panel


def test_panel_waits_when_no_reports(monkeypatch):
    fake=MagicMock()
    fake.session_state={}
    fake.markdown=MagicMock(); fake.info=MagicMock(); fake.caption=MagicMock()
    monkeypatch.setattr("atlas.ui.regime_intelligence_panel.st",fake)
    result=render_regime_intelligence_panel()
    assert result["status"]=="WAITING_FOR_REPORTS"
    assert result["execution_enabled"] is False


def test_panel_displays_stored_report_without_data_fetch(monkeypatch):
    report={"raw_regime":"TREND","stable_regime":"RANGE","candidate_regime":"TREND","candidate_confirmations":2,
             "stability":{"status":"MIXED","stability_score":0.55,"transition_count":3},"warnings":["candidate pending"]}
    conflict={"conflict_score":45,"status":"CAUTION","direction_bias":"UP",
              "per_timeframe":[("1h","TREND",0.8,"UP")],"warnings":[]}
    fake=MagicMock()
    fake.session_state={"atlas_regime_intelligence_report":report,"atlas_regime_conflict_report":conflict}
    fake.markdown=MagicMock(); fake.info=MagicMock(); fake.caption=MagicMock(); fake.warning=MagicMock(); fake.metric=MagicMock(); fake.columns=lambda n:[MagicMock(metric=MagicMock()) for _ in range(n)]; fake.dataframe=MagicMock()
    monkeypatch.setattr("atlas.ui.regime_intelligence_panel.st",fake)
    result=render_regime_intelligence_panel()
    assert result["status"]=="AVAILABLE" and not result["execution_enabled"]
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from atlas.ui.regime_intelligence_panel import update_regime_report_from_candles


def bars(n=65, interval=300, step=0.2, start=None):
    start=start or datetime(2026,1,1,tzinfo=timezone.utc)
    data=[]
    for i in range(n):
        p=100+i*step
        data.append(SimpleNamespace(timestamp=start+timedelta(seconds=i*interval),high=p+0.3,low=p-0.3,close=p))
    return data


def test_closed_candle_filter_and_pipeline_session_state():
    state={}
    data=bars()
    now=data[-1].timestamp+timedelta(seconds=299)
    r=update_regime_report_from_candles(state,data,"5m",now=now)
    assert r["status"]=="AVAILABLE"
    assert r["closed_candles"]==64
    assert "atlas_regime_intelligence_report" in state
    duplicate=update_regime_report_from_candles(state,data,"5m",now=now)
    assert duplicate["status"]=="AVAILABLE"


def test_insufficient_closed_bars_report_not_created():
    state={}
    data=bars(20)
    r=update_regime_report_from_candles(state,data,"5m",now=data[-1].timestamp+timedelta(seconds=299))
    assert r["status"]=="INSUFFICIENT_CLOSED_CANDLES"
    assert "atlas_regime_intelligence_report" not in state


def test_naive_timestamp_candles_skipped():
    state={}
    data=bars()
    data[0].timestamp=data[0].timestamp.replace(tzinfo=None)
    r=update_regime_report_from_candles(state,data,"5m",now=data[-1].timestamp.replace(tzinfo=timezone.utc)+timedelta(seconds=300))
    assert r["status"]=="AVAILABLE"
def test_malformed_candle_input_fails_closed():
    state={}
    data=bars()
    data[2].high="not-a-price"
    r=update_regime_report_from_candles(state,data,"5m",now=data[-1].timestamp+timedelta(seconds=300))
    assert r["status"]=="INVALID_DATA"
    assert "atlas_regime_intelligence_report" not in state
