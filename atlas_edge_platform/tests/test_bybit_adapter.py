import pytest
from atlas_edge.bybit import BybitPublicAdapter, BybitBookState
from atlas_edge.global_book_state import BookSequenceError

def test_bybit_contract_filter_and_pagination(monkeypatch):
    adapter=BybitPublicAdapter()
    calls=[]
    def fake(path,params):
        calls.append(params.copy())
        if not params.get("cursor"):
            return {"retCode":0,"result":{"list":[
                {"symbol":"BTCUSDT","contractType":"LinearPerpetual","status":"Trading","quoteCoin":"USDT","settleCoin":"USDT","baseCoin":"BTC"},
                {"symbol":"BTCUSDC","contractType":"LinearPerpetual","status":"Trading","quoteCoin":"USDC","settleCoin":"USDC","baseCoin":"BTC"},
                {"symbol":"BTCUSDT-30DEC26","contractType":"LinearFutures","status":"Trading","quoteCoin":"USDT","settleCoin":"USDT","baseCoin":"BTC"},
            ],"nextPageCursor":"page-2"}}
        return {"retCode":0,"result":{"list":[
            {"symbol":"ETHUSDT","contractType":"LinearPerpetual","status":"Trading","quoteCoin":"USDT","settleCoin":"USDT","baseCoin":"ETH"},
        ],"nextPageCursor":""}}
    monkeypatch.setattr(adapter,"_get_json",fake)
    result=adapter.fetch_contracts()
    assert [x["symbol"] for x in result]==["BTCUSDT","ETHUSDT"]
    assert len(calls)==2

def test_bybit_book_snapshot_and_delta():
    state=BybitBookState("BTCUSDT",depth=50)
    snap={"topic":"orderbook.50.BTCUSDT","type":"snapshot","ts":1790000000000,"cts":1790000000000,"data":{"s":"BTCUSDT","u":100,"seq":900,"b":[["100","2"]],"a":[["101","3"]]}}
    first=state.apply_message(snap)
    assert first["sequence"]=="100"
    update={"topic":"orderbook.50.BTCUSDT","type":"delta","ts":1790000000100,"cts":1790000000100,"data":{"s":"BTCUSDT","u":101,"seq":901,"b":[["100","4"]],"a":[]}}
    second=state.apply_message(update)
    assert second["bids"][0]==["100","4"] and second["sequence"]=="101"

def test_bybit_rejects_missing_update_id():
    state=BybitBookState("BTCUSDT")
    state.load_snapshot({"type":"snapshot","ts":1790000000000,"data":{"s":"BTCUSDT","u":100,"seq":900,"b":[["100","1"]],"a":[["101","1"]]}})
    with pytest.raises(BookSequenceError):
        state.apply_message({"topic":"orderbook.50.BTCUSDT","type":"delta","ts":1790000000100,"data":{"s":"BTCUSDT","u":102,"seq":902,"b":[],"a":[]}})
    assert state.valid is False

def test_bybit_normalizes_rest_snapshot():
    result=BybitPublicAdapter().normalize_orderbook("BTCUSDT",{"s":"BTCUSDT","b":[["100","1"]],"a":[["101","2"]],"ts":1790000000000,"u":100,"seq":900,"cts":1790000000000})
    assert result["venue"]=="bybit" and result["sequence"]=="100"
    assert result["cross_sequence"]=="900" and result["sequence_valid"] is False