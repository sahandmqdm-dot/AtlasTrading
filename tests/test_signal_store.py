from atlas.trading.signal_store import SignalStore

def sig(side="LONG", ts=1000):
    return {"symbol":"BTCUSDT","timeframe":"15m","direction":side,"signal_ts":ts,
            "entry_reference":100,"stop_loss":98 if side=="LONG" else 102,
            "take_profit":104 if side=="LONG" else 96,"confidence_score":65,"reasons":["test"]}

def test_record_dedupe_and_cooldown(tmp_path):
    s=SignalStore(tmp_path/"x.db")
    a=s.record(sig()); assert a is not None
    assert s.record(sig())==a
    assert s.record(sig(ts=2000)) is None

def test_long_target_outcome(tmp_path):
    s=SignalStore(tmp_path/"x.db"); i=s.record(sig())
    out=s.evaluate(i,[{"timestamp_ms":2000,"high":105,"low":99,"close":104}])
    assert out["outcome"]=="WIN" and out["result_r"]==2

def test_same_bar_stop_target_ambiguous(tmp_path):
    s=SignalStore(tmp_path/"x.db"); i=s.record(sig())
    out=s.evaluate(i,[{"timestamp_ms":2000,"high":105,"low":97,"close":101}])
    assert out["outcome"]=="AMBIGUOUS" and out["result_r"] is None

def test_short_stop_loss(tmp_path):
    s=SignalStore(tmp_path/"x.db"); i=s.record(sig("SHORT"))
    out=s.evaluate(i,[{"timestamp_ms":2000,"high":103,"low":99,"close":102}])
    assert out["outcome"]=="LOSS" and out["result_r"]==-1

def test_no_forward_candle_keeps_open(tmp_path):
    s=SignalStore(tmp_path/"x.db"); i=s.record(sig())
    out=s.evaluate(i,[{"timestamp_ms":500,"high":102,"low":99,"close":100}])
    assert out["status"]=="OPEN"

def test_stats_only_resolved_trades(tmp_path):
    s=SignalStore(tmp_path/"x.db"); i=s.record(sig())
    s.evaluate(i,[{"timestamp_ms":2000,"high":105,"low":99,"close":104}])
    stats=s.stats()
    assert stats["resolved_count"]==1 and stats["win_rate_pct"]==100
    assert stats["expectancy_r"]==2 and stats["profit_factor"] is None


def test_signal_store_rejects_invalid_timestamp_and_nonfinite_prices(tmp_path):
    import math
    import pytest
    s=SignalStore(tmp_path/'x.db')
    bad=sig(ts=float('nan'))
    with pytest.raises(ValueError,match='timestamp'):
        s.record(bad)
    bad=sig(); bad['entry_reference']=math.inf
    with pytest.raises(ValueError,match='finite and positive'):
        s.record(bad)


def test_evaluate_rejects_duplicate_or_invalid_candles(tmp_path):
    import pytest
    s=SignalStore(tmp_path/'x.db'); sid=s.record(sig())
    candle={'timestamp_ms':2000,'high':105,'low':99,'close':104}
    with pytest.raises(ValueError,match='Duplicate evaluation candle'):
        s.evaluate(sid,[candle,candle])
    with pytest.raises(ValueError,match='Invalid evaluation candle'):
        s.evaluate(sid,[{'timestamp_ms':2000,'high':99,'low':105,'close':104}])


def test_timing_is_scored_for_late_target_hit(tmp_path):
    s=SignalStore(tmp_path/"timing.db")
    signal=sig(ts=1_000_000)
    signal.update(expected_time_min_seconds=2*3600, expected_time_max_seconds=5*3600, prediction_expiry_seconds=24*3600)
    sid=s.record(signal)
    hit_ts=1_000_000 + 17*3600*1000
    out=s.evaluate(sid,[{"timestamp_ms":hit_ts,"high":105,"low":99,"close":104}])
    assert out["outcome"] == "WIN"
    assert out["temporal_status"] == "LATE"
    assert out["target_elapsed_seconds"] == 17*3600
    assert out["temporal_error_seconds"] == 17*3600 - 3.5*3600


def test_timing_marks_stop_before_target(tmp_path):
    s=SignalStore(tmp_path/"stop.db")
    signal=sig("SHORT", ts=1_000_000)
    signal.update(expected_time_min_seconds=2*3600, expected_time_max_seconds=5*3600, prediction_expiry_seconds=24*3600)
    sid=s.record(signal)
    out=s.evaluate(sid,[{"timestamp_ms":1_001_000,"high":103,"low":99,"close":102}])
    assert out["outcome"] == "LOSS"
    assert out["temporal_status"] == "STOP_BEFORE_TARGET"
    assert out["target_hit_ts_ms"] is None


def test_timing_without_forecast_window_is_unscored(tmp_path):
    s=SignalStore(tmp_path/"unscored.db"); sid=s.record(sig(ts=1_000_000))
    out=s.evaluate(sid,[{"timestamp_ms":1_001_000,"high":105,"low":99,"close":104}])
    assert out["outcome"] == "WIN"
    assert out["temporal_status"] == "HIT_UNSCORED"
    assert out["target_elapsed_seconds"] == 1


def test_prediction_time_window_validation(tmp_path):
    import pytest
    s=SignalStore(tmp_path/"invalid-window.db")
    signal=sig(); signal["expected_time_min_seconds"] = 300
    with pytest.raises(ValueError, match="both expected_time"):
        s.record(signal)
    signal=sig(); signal.update(expected_time_min_seconds=600, expected_time_max_seconds=300, prediction_expiry_seconds=900)
    with pytest.raises(ValueError, match="cannot exceed"):
        s.record(signal)


def test_timing_stats_are_separate_from_trade_stats(tmp_path):
    s=SignalStore(tmp_path/"timing-stats.db")
    signal=sig(ts=1_000_000)
    signal.update(expected_time_min_seconds=2*3600, expected_time_max_seconds=5*3600, prediction_expiry_seconds=24*3600)
    sid=s.record(signal)
    hit_ts=1_000_000 + 17*3600*1000
    s.evaluate(sid,[{"timestamp_ms":hit_ts,"high":105,"low":99,"close":104}])
    timing=s.timing_stats()
    assert timing["timed_target_hits"] == 1
    assert timing["late"] == 1
    assert timing["mean_absolute_time_error_seconds"] == 48600.0
    assert s.stats()["wins"] == 1


def test_signal_store_migrates_legacy_schema_additively(tmp_path):
    import sqlite3
    db=tmp_path/"legacy.db"
    with sqlite3.connect(db) as c:
        c.execute("""CREATE TABLE signals (
            id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
            side TEXT NOT NULL, signal_ts INTEGER NOT NULL, entry REAL NOT NULL,
            stop REAL NOT NULL, target REAL NOT NULL, score REAL NOT NULL,
            reasons TEXT NOT NULL, provider TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'OPEN', outcome TEXT, exit_price REAL,
            exit_ts INTEGER, result_r REAL, mfe_r REAL, mae_r REAL,
            created_ts INTEGER NOT NULL,
            UNIQUE(symbol,timeframe,side,signal_ts)
        )""")
        c.execute("INSERT INTO signals(symbol,timeframe,side,signal_ts,entry,stop,target,score,reasons,created_ts) VALUES('BTCUSDT','15m','LONG',1000,100,98,104,65,'[]',1)")
    store=SignalStore(db)
    rows=store.history()
    assert len(rows)==1 and rows[0]["symbol"]=="BTCUSDT"
    assert rows[0]["temporal_status"]=="UNCONFIGURED"
    assert "expected_time_min_seconds" in rows[0]



def test_tp1_tp2_are_recorded_and_timed_independently(tmp_path):
    s = SignalStore(tmp_path / "multi-target.db")
    signal = sig(ts=1_000_000)
    signal["targets"] = [
        {"key": "TP1", "price": 102, "expected_time_min_seconds": 1800,
         "expected_time_max_seconds": 3600, "prediction_expiry_seconds": 7200},
        {"key": "TP2", "price": 104, "expected_time_min_seconds": 4 * 3600,
         "expected_time_max_seconds": 6 * 3600, "prediction_expiry_seconds": 12 * 3600},
    ]
    sid = s.record(signal)
    candles = [
        {"timestamp_ms": 1_000_000 + 2 * 3600 * 1000, "high": 103, "low": 99, "close": 102},
        {"timestamp_ms": 1_000_000 + 17 * 3600 * 1000, "high": 105, "low": 101, "close": 104},
    ]
    rows = s.evaluate_targets(sid, candles)
    by_key = {row["target_key"]: row for row in rows}
    assert by_key["TP1"]["temporal_status"] == "LATE"
    assert by_key["TP1"]["elapsed_seconds"] == 7200
    assert by_key["TP2"]["temporal_status"] == "AFTER_EXPIRY"
    assert by_key["TP2"]["elapsed_seconds"] == 17 * 3600
    assert s.target_timing_stats()["target_count"] == 2


def test_target_journal_marks_stop_before_tp(tmp_path):
    s = SignalStore(tmp_path / "target-stop.db")
    sid = s.record(sig("LONG", ts=1_000_000))
    rows = s.evaluate_targets(sid, [
        {"timestamp_ms": 1_001_000, "high": 101, "low": 97, "close": 98}
    ])
    assert rows[0]["temporal_status"] == "STOP_BEFORE_TARGET"
    assert rows[0]["hit_ts_ms"] is None


def test_target_journal_marks_same_bar_stop_and_tp_ambiguous(tmp_path):
    s = SignalStore(tmp_path / "target-ambiguous.db")
    sid = s.record(sig("LONG", ts=1_000_000))
    rows = s.evaluate_targets(sid, [
        {"timestamp_ms": 1_001_000, "high": 105, "low": 97, "close": 101}
    ])
    assert rows[0]["temporal_status"] == "AMBIGUOUS"


def test_target_journal_legacy_single_tp_is_migrated_as_tp1(tmp_path):
    import sqlite3
    db = tmp_path / "legacy-target.db"
    with sqlite3.connect(db) as c:
        c.execute("""CREATE TABLE signals (
            id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
            side TEXT NOT NULL, signal_ts INTEGER NOT NULL, entry REAL NOT NULL,
            stop REAL NOT NULL, target REAL NOT NULL, score REAL NOT NULL,
            reasons TEXT NOT NULL, provider TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'OPEN', outcome TEXT, exit_price REAL,
            exit_ts INTEGER, result_r REAL, mfe_r REAL, mae_r REAL,
            created_ts INTEGER NOT NULL,
            UNIQUE(symbol,timeframe,side,signal_ts)
        )""")
        c.execute("""INSERT INTO signals(symbol,timeframe,side,signal_ts,entry,stop,target,score,reasons,created_ts)
            VALUES('BTCUSDT','15m','LONG',1000,100,98,104,65,'[]',1)""")
    store = SignalStore(db)
    targets = store.target_history(1)
    assert len(targets) == 1
    assert targets[0]["target_key"] == "TP1"
    assert targets[0]["target_price"] == 104


def test_multi_target_rejects_wrong_side_and_invalid_timing(tmp_path):
    import pytest
    s = SignalStore(tmp_path / "target-validation.db")
    signal = sig(ts=1_000_000)
    signal["targets"] = [{"key": "TP2", "price": 99}]
    with pytest.raises(ValueError, match="wrong side"):
        s.record(signal)
    signal = sig(ts=1_000_000)
    signal["targets"] = [{"key": "TP1", "price": 102,
                          "expected_time_min_seconds": 600,
                          "expected_time_max_seconds": 300,
                          "prediction_expiry_seconds": 900}]
    with pytest.raises(ValueError, match="cannot exceed"):
        s.record(signal)


def test_recent_targets_join_signal_metadata(tmp_path):
    s = SignalStore(tmp_path / "recent-targets.db")
    signal = sig(ts=1_000_000)
    signal["targets"] = [{"key": "TP1", "price": 102}, {"key": "TP2", "price": 104}]
    sid = s.record(signal)
    rows = s.recent_targets()
    assert len(rows) == 2
    assert {row["target_key"] for row in rows} == {"TP1", "TP2"}
    assert all(row["symbol"] == "BTCUSDT" and row["signal_id"] == sid for row in rows)
