from atlas.market_data.fx_collector import collect_once


def test_collect_once_persists_sources_and_consensus(monkeypatch, tmp_path):
    from atlas.market_data.price_to_day import PriceToDayError
    monkeypatch.setattr("atlas.market_data.price_to_day.fetch_usd_irr", lambda: (_ for _ in ()).throw(PriceToDayError("offline")))
    monkeypatch.setattr("atlas.market_data.iran_fx.fetch_iran_fx", lambda: {
        "status":"multi_source","rate_toman":300000,"source_count":2,
        "received_at":1000,"timestamp":1000,"stale":False,
        "sources":[
            {"provider":"srcA","rate_toman":299900,"timestamp":None,"basis":"book"},
            {"provider":"srcB","rate_toman":300100,"timestamp":None,"basis":"book"},
        ]})
    out=collect_once(tmp_path/"hist.sqlite")
    assert out["saved"]==3
    from atlas.market_data.fx_history import FXHistoryStore
    db=FXHistoryStore(tmp_path/"hist.sqlite")
    assert db.count(market="USDT")==3
    assert db.latest("AtlasConsensus","USDT")["price_toman"]==300000


def test_collect_once_persists_usd_reference_separately_from_usdt(monkeypatch, tmp_path):
    from atlas.market_data.fx_history import FXHistoryStore
    monkeypatch.setattr("atlas.market_data.iran_fx.fetch_iran_fx", lambda: {
        "status": "single_source", "rate_toman": 300000, "source_count": 1,
        "received_at": 2000, "timestamp": 2000, "stale": False,
        "sources": [{"provider": "LocalUSDT", "rate_toman": 300000,
                     "timestamp": 1990, "basis": "exchange_quote"}],
    })
    monkeypatch.setattr("atlas.market_data.price_to_day.fetch_usd_irr", lambda: {
        "status": "fresh", "stale": False, "rate_toman_per_usd": "287200",
        "source_timestamp": 1995, "received_timestamp": 2000,
        "source_time": "2026-12-14T00:00:00+00:00", "basis": "independent USD cash reference",
    })
    path = tmp_path / "separate-fx.sqlite"
    result = collect_once(path)
    store = FXHistoryStore(path)
    assert result["usd_irr_status"] == "fresh"
    assert store.count(market="USDT") == 2  # source + consensus
    assert store.count(market="USD") == 1
    assert store.latest("PriceToDay", "USD")["price_toman"] == 287200


def test_collector_does_not_persist_stale_usdt_or_usd_quotes(monkeypatch, tmp_path):
    from atlas.market_data.fx_history import FXHistoryStore
    monkeypatch.setattr("atlas.market_data.iran_fx.fetch_iran_fx", lambda: {
        "status": "stale", "rate_toman": 300000, "source_count": 1,
        "received_at": 2000, "timestamp": 1000, "stale": True,
        "sources": [{"provider": "OldUSDT", "rate_toman": 300000,
                     "timestamp": 1000, "basis": "old_quote"}],
    })
    monkeypatch.setattr("atlas.market_data.price_to_day.fetch_usd_irr", lambda: {
        "status": "stale", "stale": True, "rate_toman_per_usd": "287200",
        "source_timestamp": 1000, "received_timestamp": 2000,
        "source_time": "old", "basis": "stale USD reference",
    })
    path = tmp_path / "stale-fx.sqlite"
    result = collect_once(path)
    store = FXHistoryStore(path)
    assert result["saved"] == 0
    assert store.count(market="USDT") == 0
    assert store.count(market="USD") == 0
