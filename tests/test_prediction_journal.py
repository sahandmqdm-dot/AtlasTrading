import sqlite3
import pytest
from atlas.ai.prediction_journal import PredictionJournal

def record(j, **kw):
    return j.record(symbol='BTCUSDT',timeframe='15m',horizon_bars=2,agent='trend',provider='test',model='mock',side='LONG',confidence=.7,entry_close=100,context={'x':1},created_ts=900,**kw)

def test_record_idempotent(tmp_path):
    j=PredictionJournal(tmp_path/'j.db'); a=record(j); b=record(j)
    assert a==b
    with sqlite3.connect(j.path) as c: assert c.execute('select count(*) from ai_predictions').fetchone()[0]==1

def test_resolve_after_horizon_only(tmp_path):
    j=PredictionJournal(tmp_path/'j.db'); pid=record(j)
    candles=[{'timestamp_ms':900000,'close':101}]
    assert j.resolve(pid,candles=candles)['status']=='PENDING'
    candles=[{'timestamp_ms':900000,'close':101},{'timestamp_ms':1800000,'close':105}]
    result=j.resolve(pid,candles=candles)
    assert result['status']=='RESOLVED' and result['directional_score']==1 and result['forward_return']==pytest.approx(.05)

def test_hold_not_scored_directionally(tmp_path):
    j=PredictionJournal(tmp_path/'j.db')
    pid=j.record(symbol='ETHUSDT',timeframe='1h',horizon_bars=1,agent='a',provider='p',model='m',side='HOLD',confidence=0,entry_close=10,context={},created_ts=3600)
    r=j.resolve(pid,candles=[{'timestamp_ms':3600000,'close':11}])
    assert r['directional_score'] is None
    assert j.stats()['sample_size']==0

def test_validation(tmp_path):
    j=PredictionJournal(tmp_path/'j.db')
    with pytest.raises(ValueError):
        j.record(symbol='x',timeframe='1m',horizon_bars=1,agent='a',provider='p',model='m',side='HOLD',confidence=.5,entry_close=10,context={})
    with pytest.raises(ValueError):
        j.record(symbol='x',timeframe='1m',horizon_bars=0,agent='a',provider='p',model='m',side='LONG',confidence=.5,entry_close=10,context={})


def test_neutral_band_not_scored(tmp_path):
    j=PredictionJournal(tmp_path/'j.db')
    pid=record(j)
    result=j.resolve(pid,candles=[{'timestamp_ms':900000,'close':100.01},{'timestamp_ms':1800000,'close':100.02}],neutral_band_bps=5)
    assert result['status']=='RESOLVED' and result['directional_score'] is None

def test_duplicate_candle_timestamp_rejected(tmp_path):
    j=PredictionJournal(tmp_path/'j.db'); pid=record(j)
    with pytest.raises(ValueError,match='duplicate'):
        j.resolve(pid,candles=[{'timestamp_ms':900000,'close':101},{'timestamp_ms':900000,'close':102}])

def test_stats_calibration_brier(tmp_path):
    j=PredictionJournal(tmp_path/'j.db'); pid=record(j)
    result=j.resolve(pid,candles=[{'timestamp_ms':900000,'close':101},{'timestamp_ms':1800000,'close':102}])
    stats=j.stats()
    assert stats['sample_size']==1 and stats['directional_accuracy']==1
    assert stats['brier_score']==pytest.approx((.7-1)**2)
    assert stats['calibration_bins'][0]['n']==1

def test_future_horizon_gap_rejected(tmp_path):
    j=PredictionJournal(tmp_path/'j.db'); pid=record(j)
    with pytest.raises(ValueError,match='gap'):
        j.resolve(pid,candles=[{'timestamp_ms':900000,'close':101},{'timestamp_ms':2700000,'close':102}])


def test_resolver_uses_candle_close_time_and_excludes_unclosed_candles(tmp_path):
    j=PredictionJournal(tmp_path/'j.db'); pid=record(j)
    # Prediction timestamp is 900,000ms. The first future candle is not closed yet.
    candles=[
        {'timestamp_ms':0,'close':101},
        { 'timestamp_ms':900000,'close':102},
        { 'timestamp_ms':1800000,'close':103},
    ]
    r=j.resolve(pid,candles=candles,now_ms=1700000)
    assert r['status']=='PENDING'  # only the first eligible candle has fully closed
    r=j.resolve(pid,candles=candles,now_ms=2700000)
    assert r['status']=='RESOLVED' and r['future_close']==103

def test_resolver_rejects_unknown_timeframe(tmp_path):
    j=PredictionJournal(tmp_path/'j.db')
    pid=j.record(symbol='BTCUSDT',timeframe='7m',horizon_bars=1,agent='a',provider='p',model='m',side='LONG',confidence=.6,entry_close=100,context={},created_ts=900)
    with pytest.raises(ValueError,match='unsupported timeframe'):
        j.resolve(pid,candles=[{'timestamp_ms':900000,'close':101}],now_ms=3000000)


def test_agent_scorecard_keeps_forecast_horizons_separate(tmp_path):
    j = PredictionJournal(tmp_path / 'j.db')
    # Two horizons are scored independently, preventing overlapping outcomes from
    # being pooled as if they were independent observations.
    for horizon, side, close in [(1, 'LONG', 101), (4, 'LONG', 99)]:
        pid = j.record(symbol='BTCUSDT', timeframe='15m', horizon_bars=horizon,
            agent='trend', provider='test', model='mock', side=side, confidence=.7,
            entry_close=100, context={'h':horizon}, created_ts=900)
        candles = [{'timestamp_ms':900000,'close':101}]
        if horizon == 4:
            candles = [{'timestamp_ms':900000+i*900000,'close':close} for i in range(4)]
        j.resolve(pid, candles=candles, now_ms=10_000_000)
    report = j.agent_scorecard(minimum_samples=2)
    assert report['resolved_directional_samples'] == 2
    assert [r['horizon_bars'] for r in report['reports']] == [1, 4]
    assert all(r['scorecard']['scores'][0].samples == 1 for r in report['reports'])
    assert all(not r['scorecard']['scores'][0].eligible_for_rank for r in report['reports'])


def test_agent_scorecard_filter_and_validation(tmp_path):
    j = PredictionJournal(tmp_path / 'j.db')
    pid = record(j)
    j.resolve(pid, candles=[{'timestamp_ms':900000,'close':101},
                            {'timestamp_ms':1800000,'close':102}], now_ms=5000000)
    assert j.agent_scorecard(symbol='ETHUSDT')['resolved_directional_samples'] == 0
    assert j.agent_scorecard(horizon_bars=1)['resolved_directional_samples'] == 0
    with pytest.raises(ValueError):
        j.agent_scorecard(minimum_samples=0)
    with pytest.raises(ValueError):
        j.agent_scorecard(horizon_bars=0)


def test_resolver_excludes_in_progress_candle_and_requires_first_future_open(tmp_path):
    j = PredictionJournal(tmp_path / 'j.db')
    pid = record(j)  # prediction at 900,000ms, exactly on a 15m boundary
    # The current/earlier candle is not post-prediction evidence. Missing the
    # first expected future candle must fail closed instead of using a later one.
    with pytest.raises(ValueError, match='first fully post-prediction'):
        j.resolve(pid, candles=[
            {'timestamp_ms': 0, 'close': 100},
            {'timestamp_ms': 1800000, 'close': 102},
            {'timestamp_ms': 2700000, 'close': 103},
        ], now_ms=4000000)



def test_adaptive_evidence_no_history_fail_closed(tmp_path):
    journal=PredictionJournal(tmp_path/'adaptive.db')
    report=journal.adaptive_evidence()
    assert report['status']=='NO_HISTORY' and report['weights']==[]


def test_regime_column_migration_and_adaptive_sample_gate(tmp_path):
    journal=PredictionJournal(tmp_path/'adaptive-migration.db')
    pid=journal.record(symbol='BTCUSDT',timeframe='15m',horizon_bars=1,agent='agent-x',provider='p',model='m',side='LONG',confidence=.7,entry_close=100,context={},created_ts=900,regime='TREND')
    result=journal.resolve(pid,candles=[{'timestamp_ms':900000,'close':101}],now_ms=2000000)
    report=journal.adaptive_evidence(minimum_samples=2)
    assert result['regime']=='TREND'
    assert report['status']=='INSUFFICIENT_SAMPLE' and report['weights'][0].status=='UNRANKED'


def test_existing_schema_migrates_regime_column(tmp_path):
    path=tmp_path/'legacy.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE ai_predictions (id TEXT PRIMARY KEY, created_ts INTEGER NOT NULL, created_ts_ms INTEGER NOT NULL, symbol TEXT NOT NULL, timeframe TEXT NOT NULL, horizon_bars INTEGER NOT NULL, agent TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, side TEXT NOT NULL, confidence REAL NOT NULL, entry_close REAL NOT NULL, context_hash TEXT NOT NULL, summary TEXT NOT NULL, evidence_json TEXT NOT NULL, limitations_json TEXT NOT NULL, resolved_ts INTEGER, future_close REAL, forward_return REAL, directional_score REAL, status TEXT NOT NULL DEFAULT \'PENDING\')')
    journal=PredictionJournal(path)
    with sqlite3.connect(path) as conn:
        columns = [r[1] for r in conn.execute('pragma table_info(ai_predictions)')]
        assert 'regime' in columns and 'source_candle_ts_ms' in columns


def test_source_candle_key_deduplicates_repeated_scans(tmp_path):
    journal = PredictionJournal(tmp_path / "source-key.db")
    kwargs = dict(symbol="BTCUSDT", timeframe="15m", horizon_bars=1,
        agent="trend", provider="bitget", model="atlas/1", side="LONG",
        confidence=.7, entry_close=100, context={"candle": 900000},
        created_ts=1800, created_ts_ms=1800000, source_candle_ts_ms=900000)
    first = journal.record(**kwargs)
    kwargs["created_ts"] = 1801
    kwargs["created_ts_ms"] = 1801000
    kwargs["context"] = {"candle": 900000, "retry": True}
    second = journal.record(**kwargs)
    assert first == second
    with sqlite3.connect(journal.path) as conn:
        assert conn.execute("select count(*) from ai_predictions").fetchone()[0] == 1


def test_source_candle_timestamp_validation(tmp_path):
    journal = PredictionJournal(tmp_path / "source-invalid.db")
    with pytest.raises(ValueError, match="source_candle_ts_ms"):
        record(journal, source_candle_ts_ms=0)


def test_resolver_waits_until_first_future_candle_opens(tmp_path):
    journal = PredictionJournal(tmp_path / "wait-first-candle.db")
    pid = journal.record(symbol='BTCUSDT', timeframe='15m', horizon_bars=1, agent='trend', provider='test', model='mock', side='LONG', confidence=.7, entry_close=100, context={'x': 1}, created_ts=1000)  # 1,000,000ms; next 15m open is 1,800,000ms
    earlier_only = [{'timestamp_ms': 900000, 'close': 101}]
    result = journal.resolve(pid, candles=earlier_only, now_ms=1_100_000)
    assert result['status'] == 'PENDING'
    future = [{'timestamp_ms': 1800000, 'close': 102}]
    result = journal.resolve(pid, candles=future, now_ms=2_700_000)
    assert result['status'] == 'RESOLVED'
    assert result['future_close'] == 102


def test_resolver_waits_until_first_future_candle_is_closed(tmp_path):
    journal = PredictionJournal(tmp_path / "wait-unclosed-candle.db")
    pid = journal.record(symbol='BTCUSDT', timeframe='15m', horizon_bars=1,
        agent='trend', provider='test', model='mock', side='LONG', confidence=.7,
        entry_close=100, context={'x': 1}, created_ts=1000)  # 1,000,000ms
    # First eligible candle opens at 1,800,000ms. Router excludes it while
    # forming, so an earlier-only batch is still normal until 2,700,000ms.
    earlier_only = [{'timestamp_ms': 900000, 'close': 101}]
    result = journal.resolve(pid, candles=earlier_only, now_ms=2_000_000)
    assert result['status'] == 'PENDING'
    with pytest.raises(ValueError, match='first fully post-prediction'):
        journal.resolve(pid, candles=earlier_only, now_ms=2_700_001)


def test_agent_scorecard_counts_shared_source_candle_as_one_cluster(tmp_path):
    j = PredictionJournal(tmp_path / 'cluster.db')
    for index, symbol in enumerate(('BTCUSDT', 'ETHUSDT')):
        prediction_ms = 1800000 + index * 900000
        source_candle_ms = 900000 + index * 900000
        pid = j.record(symbol=symbol, timeframe='15m', horizon_bars=1,
            agent='trend', provider='test', model='mock', side='LONG', confidence=.7,
            entry_close=100, context={'symbol': symbol}, created_ts=prediction_ms // 1000,
            source_candle_ts_ms=source_candle_ms)
        j.resolve(pid, candles=[{'timestamp_ms':prediction_ms,'close':101}], now_ms=5000000)
    report = j.agent_scorecard(minimum_samples=2, minimum_time_blocks=2)
    score = report['reports'][0]['scorecard']['scores'][0]
    assert score.samples == 2
    assert score.time_blocks == 1
    assert not score.eligible_for_rank


def test_agent_scorecard_validates_cluster_threshold_without_history(tmp_path):
    j = PredictionJournal(tmp_path / 'empty.db')
    with pytest.raises(ValueError, match='minimum_time_blocks'):
        j.agent_scorecard(minimum_time_blocks=0)


def test_agent_scorecard_exposes_non_ranked_symbol_and_regime_slices(tmp_path):
    j = PredictionJournal(tmp_path / 'j.db')
    for symbol, regime, side, future_close in [
        ('BTCUSDT', 'TREND', 'LONG', 101),
        ('ETHUSDT', 'RANGE', 'LONG', 99),
    ]:
        pid = j.record(symbol=symbol, timeframe='15m', horizon_bars=1,
            agent='trend', provider='test', model='mock', side=side,
            confidence=.7, entry_close=100, context={'symbol': symbol},
            regime=regime, created_ts=900)
        j.resolve(pid, candles=[{'timestamp_ms': 900000, 'close': future_close}], now_ms=2_000_000)
    report = j.agent_scorecard(minimum_samples=1, minimum_time_blocks=2)
    item = report['reports'][0]
    assert {x['symbol'] for x in item['symbol_diagnostics']} == {'BTCUSDT', 'ETHUSDT'}
    assert {x['regime'] for x in item['regime_diagnostics']} == {'TREND', 'RANGE'}
    assert all(x['time_blocks'] == 1 for x in item['symbol_diagnostics'])
    assert all(x['status'] == 'DESCRIPTIVE_ONLY_INSUFFICIENT_BLOCKS' for x in item['regime_diagnostics'])


def test_adaptive_evidence_does_not_mark_single_day_history_ready(tmp_path):
    journal = PredictionJournal(tmp_path / 'adaptive-one-day.db')
    for i in range(35):
        ts = 1_800_000 + i * 60_000
        pid = journal.record(symbol='BTCUSDT', timeframe='1m', horizon_bars=1,
            agent='agent-x', provider='test', model='mock', side='LONG', confidence=.7,
            entry_close=100, context={'i': i}, created_ts=ts // 1000,
            created_ts_ms=ts, source_candle_ts_ms=ts, regime='TREND')
        journal.resolve(pid, candles=[{'timestamp_ms': ts, 'close': 101}],
            now_ms=ts + 60_000)
    report = journal.adaptive_evidence(minimum_samples=30, minimum_time_blocks=30)
    assert report['status'] == 'INSUFFICIENT_SAMPLE'
    assert report['weights'][0].samples == 35
    assert report['weights'][0].status == 'UNRANKED'
    assert 'UTC-day blocks' in report['weights'][0].reason
