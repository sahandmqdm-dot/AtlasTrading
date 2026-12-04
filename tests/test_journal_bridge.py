from datetime import datetime, timezone
from types import SimpleNamespace
import pytest
from atlas.ai.advice import AgentAdvice
from atlas.ai.journal_bridge import record_pilot_result
from atlas.ai.prediction_journal import PredictionJournal

def fake_report(name, side='LONG'):
    return SimpleNamespace(agent=name,provider='mock',model='m1',advice=AgentAdvice('test',side,0.6 if side!='HOLD' else 0,(),('synthetic',)))

def fake_result(status='complete', authorized=False):
    return SimpleNamespace(status=status,execution_authorized=authorized,symbol='BTCUSDT',timeframe='15m',as_of='2026-11-29T12:00:00+00:00',reports=[fake_report('trend')],commander=fake_report('commander','HOLD'))

def test_bridge_records_multiple_horizons_and_hold(tmp_path):
    j=PredictionJournal(tmp_path/'j.db'); ids=record_pilot_result(j,fake_result(),context={'mark_price':100},entry_close=100,horizons=(1,4))
    assert len(ids)==4 and len(set(ids))==4
    assert j.stats()['sample_size']==0

def test_bridge_rejects_incomplete_result(tmp_path):
    with pytest.raises(ValueError,match='incomplete'):
        record_pilot_result(PredictionJournal(tmp_path/'j.db'),fake_result('incomplete'),context={},entry_close=1)

def test_bridge_rejects_authorized_result(tmp_path):
    with pytest.raises(ValueError,match='advisory'):
        record_pilot_result(PredictionJournal(tmp_path/'j.db'),fake_result(authorized=True),context={},entry_close=1)


def test_bridge_persists_explicit_market_regime(tmp_path):
    journal=PredictionJournal(tmp_path/'regime.db')
    ids=record_pilot_result(journal,fake_result(),context={'market_context':{'regime_detail':'TRENDING_UP'}},entry_close=100,horizons=(1,))
    import sqlite3
    with sqlite3.connect(journal.path) as conn:
        regimes=[r[0] for r in conn.execute('select regime from ai_predictions order by agent')]
    assert len(ids)==2 and regimes==['TREND','TREND']


def test_bridge_unknown_regime_is_not_guessed(tmp_path):
    journal=PredictionJournal(tmp_path/'unknown.db')
    record_pilot_result(journal,fake_result(),context={'market_context':{}},entry_close=100,horizons=(1,))
    import sqlite3
    with sqlite3.connect(journal.path) as conn:
        assert conn.execute('select distinct regime from ai_predictions').fetchall()==[('UNKNOWN',)]


def test_regime_classifier_maps_only_explicit_context():
    from atlas.ai.journal_bridge import classify_regime
    assert classify_regime({'market_context':{'regime_detail':'TRENDING_UP'}})=='TREND'
    assert classify_regime({'market_context':{'regime_detail':'RANGE_OR_UNCLEAR'}})=='RANGE'
    assert classify_regime({'market_context':{'volatility_regime':'HIGH'}})=='HIGH_VOLATILITY'
    assert classify_regime({'market_context':{}})=='UNKNOWN'


def test_market_scan_bridge_records_specialists_consensus_and_adjudicator_once_per_candle(tmp_path):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace
    from atlas.agents.base import AgentResult, SignalSide
    from atlas.ai.journal_bridge import record_market_scan

    candle_open = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    recorded = datetime(2026, 12, 1, 12, 16, tzinfo=UTC)
    audit = SimpleNamespace(engine_version="atlas-specialist-engine/1.0",
        run_id="run-1", input_sha256="a"*64, output_sha256="b"*64,
        failed_specialists=())
    scan = SimpleNamespace(
        data_quality=SimpleNamespace(allowed=True), audit=audit,
        source="bitget:usdt_futures", latest_timestamp=candle_open,
        timeframe="15m", symbol="BTCUSDT", latest_price=100.0,
        context={"regime_detail":"trending_up", "volatility_regime":"normal"},
        agent_results=(
            AgentResult("trend_analysis", SignalSide.LONG, .7, True, False, ("ema up",)),
            AgentResult("technical_analysis", SignalSide.HOLD, 0.0, False, False, ("conflict",)),
        ),
        consensus=AgentResult("orchestrator", SignalSide.LONG, .65, True, False, ("quorum",)),
        final_decision=SimpleNamespace(side="LONG", confidence=.6, status="DECIDED", reasoning=("independent",)),
    )
    journal = PredictionJournal(tmp_path / "scan-journal.db")
    first = record_market_scan(journal, scan, recorded_at=recorded)
    second = record_market_scan(journal, scan, recorded_at=recorded + timedelta(seconds=20))
    assert len(first) == 12
    assert second == first
    pending = journal.pending(limit=100)
    assert len(pending) == 12
    assert {row["agent"] for row in pending} == {"trend_analysis", "technical_analysis", "orchestrator", "final_adjudicator"}
    assert {row["horizon_bars"] for row in pending} == {1, 4, 12}
    assert all(row["source_candle_ts_ms"] == int(candle_open.timestamp() * 1000) for row in pending)
    assert all(row["regime"] == "TREND" for row in pending)


def test_market_scan_bridge_fails_closed_for_bad_quality_and_unclosed_candle(tmp_path):
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from atlas.ai.journal_bridge import record_market_scan
    journal = PredictionJournal(tmp_path / "scan-gate.db")
    scan = SimpleNamespace(data_quality=SimpleNamespace(allowed=False), audit=object())
    with pytest.raises(ValueError, match="data-quality"):
        record_market_scan(journal, scan)

    scan.data_quality = SimpleNamespace(allowed=True)
    scan.source = "bitget:usdt_futures"
    scan.latest_timestamp = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    scan.timeframe = "15m"
    scan.symbol = "BTCUSDT"
    scan.latest_price = 100.0
    scan.context = {}
    scan.agent_results = ()
    scan.consensus = SimpleNamespace(side=SimpleNamespace(value="HOLD"), eligible=False, score=0, reasons=())
    scan.final_decision = None
    with pytest.raises(ValueError, match="not yet fully closed"):
        record_market_scan(journal, scan, recorded_at=datetime(2026, 12, 1, 12, 14, tzinfo=UTC))
