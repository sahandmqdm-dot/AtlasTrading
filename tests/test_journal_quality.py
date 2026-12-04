from atlas.analysis.journal_quality import assess_decision_quality

def row(i, symbol="BTCUSDT", tf="15m"):
    return {"symbol":symbol,"timeframe":tf,"timestamp":f"2026-01-01T00:{i:02d}:00+00:00","price":100+i,"recorded_at":f"2026-01-01T00:{i:02d}:01+00:00"}

def test_small_low_diversity_archive_is_not_healthy():
    report=assess_decision_quality([row(i%6) for i in range(1256)])
    assert report["status"]=="INSUFFICIENT"
    assert report["record_count"]==1256
    assert report["distinct_decision_timestamps"]==6
    assert report["timestamp_concentration"]>0.10
    assert report["reasons"]

def test_healthy_requires_temporal_symbol_and_timeframe_coverage():
    rows=[row(i, symbol=["BTCUSDT","ETHUSDT","SOLUSDT"][i%3],tf=["15m","1h"][i%2]) for i in range(60)]
    report=assess_decision_quality(rows)
    assert report["status"]=="HEALTHY"
    assert report["record_count"]==60
    assert report["distinct_decision_timestamps"]==60
    assert report["timestamp_concentration"]<=0.20

def test_duplicate_timestamp_concentration_is_suspect():
    rows=[row(i) for i in range(40)] + [row(0) for _ in range(30)]
    report=assess_decision_quality(rows)
    assert report["status"]=="SUSPECT"
    assert report["timestamp_concentration"]>0.10
    assert report["duplicate_record_count"] == 30
    assert report["duplicate_market_keys"] == 1
