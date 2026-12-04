from atlas.market_data.fx_collector import collect_once


def test_collect_once_persists_sources_and_consensus(monkeypatch, tmp_path):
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
