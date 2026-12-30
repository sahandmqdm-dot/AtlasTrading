from decimal import Decimal

import pytest

from atlas_edge.adapters.gate import GateMarketDataError, GatePublicAdapter


def test_gate_symbol_normalization():
    assert GatePublicAdapter._symbol("BTCUSDT") == "BTC_USDT"
    assert GatePublicAdapter._symbol("ETH/USDT") == "ETH_USDT"
    assert GatePublicAdapter._symbol("币安人生/USDT") == "币安人生_USDT"
    with pytest.raises(ValueError):
        GatePublicAdapter._symbol("BTC_USDC")


def test_gate_contract_filter_keeps_all_active_usdt_perpetual_asset_classes():
    adapter = GatePublicAdapter()
    adapter._get_json = lambda path, params=None: [
        {"name":"BTC_USDT","type":"direct","quanto_multiplier":"0.0001",
         "status":"trading","in_delisting":False,"contract_type":"crypto",
         "order_price_round":"0.1","order_size_min":"1"},
        {"name":"ETH_USDT","type":"direct","quanto_multiplier":"0.01",
         "status":"delisted","in_delisting":True},
        {"name":"GOLD_USDT","type":"direct","quanto_multiplier":"1",
         "status":"trading","in_delisting":False,"contract_type":"indices"},
        {"name":"TESLA_USDT","type":"direct","quanto_multiplier":"1",
         "status":"trading","in_delisting":False,"contract_type":"stocks"},
        {"name":"EUR_USDT","type":"direct","quanto_multiplier":"1",
         "status":"trading","in_delisting":False,"contract_type":"forex"},
        {"name":"币安人生_USDT","type":"direct","quanto_multiplier":"1",
         "status":"trading","in_delisting":False},
        {"name":"BTC_USD","type":"inverse","quanto_multiplier":"1",
         "status":"trading","in_delisting":False},
    ]
    contracts = adapter.fetch_contracts()
    assert [item["symbol"] for item in contracts] == [
        "BTC_USDT", "EUR_USDT", "GOLD_USDT", "TESLA_USDT", "币安人生_USDT"
    ]
    assert contracts[0]["market_type"] == "PERPETUAL"
    assert contracts[0]["quanto_multiplier"] == "0.0001"
    assert {item["asset_class"] for item in contracts} == {
        "crypto", "forex", "indices", "stocks", "unknown"
    }
    assert all(item["contract_orientation"] == "direct" for item in contracts)


def test_gate_orderbook_normalization_and_sequence():
    adapter = GatePublicAdapter()
    result = adapter.normalize_orderbook("BTCUSDT", {
        "id": 123,
        "current": 1700000000.25,
        "update": 1700000000.20,
        "bids": [{"p":"100.0","s":"2"},{"p":"101.0","s":"1"}],
        "asks": [{"p":"103.0","s":"3"},{"p":"102.0","s":"4"}],
    })
    assert result["bids"] == [["101.0","1"],["100.0","2"]]
    assert result["asks"] == [["102.0","4"],["103.0","3"]]
    assert result["exchange_ts_ms"] == 1700000000200
    assert result["sequence"] == "123"


def test_gate_orderbook_rejects_crossed_book():
    adapter = GatePublicAdapter()
    with pytest.raises(GateMarketDataError, match="crossed_orderbook"):
        adapter.normalize_orderbook("BTC_USDT", {
            "bids":[{"p":"102","s":"1"}],
            "asks":[{"p":"101","s":"1"}],
        })


def test_gate_metrics_preserve_contract_unit_for_open_interest():
    adapter = GatePublicAdapter()
    adapter.fetch_ticker = lambda symbol: {
        "contract":symbol,"last":"100","mark_price":"101","index_price":"99",
        "funding_rate":"-0.0001","total_size":"250","volume_24h_quote":"123456",
        "change_percentage":"-1.25",
    }
    metrics = adapter.fetch_market_metrics("BTCUSDT", {
        "symbol":"BTC_USDT","quanto_multiplier":"0.001",
        "funding_interval_seconds":28800,
    })
    assert metrics["open_interest_contracts"] == "250"
    assert metrics["quanto_multiplier"] == "0.001"
    assert Decimal(metrics["funding_rate"]) == Decimal("-0.0001")
    assert metrics["market_type"] == "PERPETUAL"


def test_gate_candles_are_sorted_and_validated():
    adapter = GatePublicAdapter()
    adapter._get_json = lambda path, params=None: [
        {"t":1700000060,"o":"10","h":"12","l":"9","c":"11","v":"5"},
        {"t":1700000000,"o":"9","h":"11","l":"8","c":"10","v":"4"},
    ]
    rows = adapter.fetch_candles("BTCUSDT","1m",2)
    assert [row["timestamp_seconds"] for row in rows] == [1700000000,1700000060]
    assert rows[0]["volume_contracts"] == "4"