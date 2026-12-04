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


def test_stats_include_risk_adjusted_metrics_and_excursions(tmp_path):
    s=SignalStore(tmp_path/"metrics.db")
    sid=s.record(sig(ts=1000), cooldown_seconds=0)
    s.evaluate(sid,[{"timestamp_ms":2000,"high":105,"low":99,"close":104}])
    stats=s.stats()
    assert stats["total_r"] == 2
    assert stats["max_drawdown_r"] == 0
    assert stats["average_mfe_r"] == 2.5
    assert stats["average_mae_r"] == -0.5
    assert stats["sharpe_per_trade"] is None  # one trade: insufficient variance sample
    assert "Gross R diagnostics only" in stats["note"]


def test_stats_count_ambiguous_separately_and_exclude_from_metrics(tmp_path):
    s=SignalStore(tmp_path/"ambiguous_stats.db")
    ambiguous_id=s.record(sig(ts=1000), cooldown_seconds=0)
    s.evaluate(ambiguous_id,[{"timestamp_ms":2000,"high":105,"low":97,"close":101}])
    win_id=s.record(sig(ts=3000), cooldown_seconds=0)
    s.evaluate(win_id,[{"timestamp_ms":4000,"high":105,"low":99,"close":104}])
    stats=s.stats()
    assert stats["ambiguous_count"]==1
    assert stats["resolved_count"]==1
    assert stats["wins"]==1 and stats["expectancy_r"]==2
