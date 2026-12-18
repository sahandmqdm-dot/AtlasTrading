import pytest
from atlas.market_data.fx_history import FXHistoryStore


def test_insert_latest_and_range(tmp_path):
    store=FXHistoryStore(tmp_path/"fx.sqlite")
    store.add("Alanchand","USDT",299950,source_timestamp=90,received_timestamp=100,basis="reference")
    store.add("Nobitex","USDT",300100,source_timestamp=None,received_timestamp=101,basis="orderbook_mid")
    assert store.count(market="usdt")==2
    assert store.latest("Nobitex","usdt")["price_toman"]==300100
    assert len(store.range("USDT",99,102))==2


def test_duplicate_is_idempotent(tmp_path):
    store=FXHistoryStore(tmp_path/"fx.sqlite")
    a=store.add("x","USD",300000,received_timestamp=5)
    b=store.add("x","USD",300000,received_timestamp=5)
    assert a==b and store.count()==1


def test_invalid_values_rejected(tmp_path):
    store=FXHistoryStore(tmp_path/"fx.sqlite")
    with pytest.raises(ValueError): store.add("x","USDT",0)
    with pytest.raises(ValueError): store.add("","USDT",300000)


def test_prune(tmp_path):
    store=FXHistoryStore(tmp_path/"fx.sqlite")
    store.add("x","USDT",300000,received_timestamp=10)
    store.add("x","USDT",301000,received_timestamp=20)
    assert store.prune(15)==1
    assert store.count()==1
