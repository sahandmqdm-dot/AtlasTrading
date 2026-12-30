from atlas_edge.adapters.global_perp import (
    BitgetPublicAdapter, MexcPublicAdapter, KucoinFuturesPublicAdapter,
)


def test_bitget_contract_filter_and_orderbook_normalization(monkeypatch):
    adapter = BitgetPublicAdapter()
    monkeypatch.setattr(adapter, "_request_json", lambda method, url: {
        "code": "00000",
        "data": [
            {"symbol": "BTCUSDT", "baseCoin": "BTC", "quoteCoin": "USDT",
             "symbolType": "perpetual", "symbolStatus": "normal"},
            {"symbol": "BTCUSDC", "baseCoin": "BTC", "quoteCoin": "USDC",
             "symbolType": "perpetual", "symbolStatus": "normal"},
            {"symbol": "BTCUSDT_UMCBL", "baseCoin": "BTC", "quoteCoin": "USDT",
             "symbolType": "delivery", "symbolStatus": "normal"},
        ],
    })
    contracts = adapter.fetch_contracts()
    assert [x["symbol"] for x in contracts] == ["BTCUSDT"]
    book = adapter.normalize_orderbook("BTCUSDT", {
        "bids": [["100", "2"]], "asks": [["101", "3"]], "ts": "1790000000000",
    })
    assert book["venue"] == "bitget"
    assert book["market_type"] == "PERPETUAL"
    assert book["sequence"] is None
    assert book["sequence_valid"] is False
    assert book["bids"] == [["100", "2"]]


def test_mexc_contract_filter_and_orderbook_normalization(monkeypatch):
    adapter = MexcPublicAdapter()
    monkeypatch.setattr(adapter, "_request_json", lambda method, url: {
        "success": True,
        "data": [
            {"symbol": "BTC_USDT", "baseCoin": "BTC", "quoteCoin": "USDT",
             "settleCoin": "USDT", "state": 0, "futureType": 1},
            {"symbol": "ETH_USDT", "baseCoin": "ETH", "quoteCoin": "USDT",
             "settleCoin": "USDT", "state": 0, "futureType": 2},
        ],
    })
    assert [x["symbol"] for x in adapter.fetch_contracts()] == ["BTC_USDT"]
    book = adapter.normalize_orderbook("BTC_USDT", {
        "bids": [[100, 2, 1]], "asks": [[101, 3, 1]],
        "timestamp": 1790000000000, "version": 12,
    })
    assert book["venue"] == "mexc"
    assert book["sequence"] == "12"
    assert book["exchange_ts_ms"] == 1790000000000


def test_kucoin_contract_filter_and_orderbook_normalization(monkeypatch):
    adapter = KucoinFuturesPublicAdapter()
    monkeypatch.setattr(adapter, "_request_json", lambda method, url: {
        "code": "200000",
        "data": [
            {"symbol": "XBTUSDTM", "baseCurrency": "XBT", "quoteCurrency": "USDT",
             "settleCurrency": "USDT", "isQuanto": True, "isInverse": False,
             "status": "Open", "expireDate": None},
            {"symbol": "XBTUSDM", "baseCurrency": "XBT", "quoteCurrency": "USD",
             "settleCurrency": "XBT", "isQuanto": True, "isInverse": True,
             "status": "Open", "expireDate": None},
            {"symbol": "ETHUSDTM", "baseCurrency": "ETH", "quoteCurrency": "USDT",
             "settleCurrency": "USDT", "isQuanto": True, "isInverse": True,
             "status": "Open", "expireDate": None},
            {"symbol": "SOLUSDTM", "baseCurrency": "SOL", "quoteCurrency": "USDT",
             "settleCurrency": "USDT", "isQuanto": True, "isInverse": False,
             "status": "Closed", "expireDate": None},
            {"symbol": "ADAUSDTM", "baseCurrency": "ADA", "quoteCurrency": "USDT",
             "settleCurrency": "USDT", "isQuanto": True, "isInverse": False,
             "status": "Open", "expireDate": 1790000000000},
        ],
    })
    assert [x["symbol"] for x in adapter.fetch_contracts()] == ["XBTUSDTM"]
    book = adapter.normalize_orderbook("XBTUSDTM", {
        "symbol": "XBTUSDTM", "bids": [[100, 2]], "asks": [[101, 3]],
        "ts": 1790000000000000000, "sequence": 123,
    })
    assert book["venue"] == "kucoin"
    assert book["sequence"] == "123"
    assert book["exchange_ts_ms"] == 1790000000000


def test_global_adapters_fail_closed_on_crossed_book():
    import pytest
    adapter = BitgetPublicAdapter()
    with pytest.raises(Exception, match="crossed_orderbook"):
        adapter.normalize_orderbook("BTCUSDT", {
            "bids": [["102", "1"]], "asks": [["101", "1"]], "ts": "1790000000000",
        })


def test_mexc_depth_commits_endpoint_is_public_and_validated(monkeypatch):
    adapter = MexcPublicAdapter()
    calls = []
    rows = [
        {"version": 102, "cts": None, "bids": [], "asks": [[101, 1, 2]]},
        {"version": 101, "cts": None, "bids": [[100, 1, 2]], "asks": []},
    ]
    def fake_request(method, url):
        calls.append((method, url))
        return {"success": True, "code": 0, "data": rows}
    monkeypatch.setattr(adapter, "_request_json", fake_request)
    assert adapter.fetch_depth_commits("BTC_USDT", 1000) == rows
    assert calls == [(
        "GET",
        "https://contract.mexc.com/api/v1/contract/depth_commits/BTC_USDT/1000",
    )]


def test_mexc_book_state_recovers_gap_from_descending_depth_commits():
    import pytest
    from atlas_edge.global_book_state import MexcBookState, BookSequenceError

    state = MexcBookState("BTC_USDT", depth=20)
    state.load_snapshot({
        "version": 100, "timestamp": 1790000000000,
        "bids": [[100, 1, 1]], "asks": [[101, 1, 1]],
    })
    trigger = {
        "channel": "push.depth", "symbol": "BTC_USDT", "ts": 1790000003000,
        "data": {
            "version": 103, "cts": 1790000003000,
            "bids": [[100, 1, 3]], "asks": [],
        },
    }
    with pytest.raises(BookSequenceError, match="mexc_gap"):
        state.apply_message(trigger)
    commits = [
        {"version": 102, "cts": None, "bids": [], "asks": [[101, 1, 2]]},
        {"version": 101, "cts": None, "bids": [[100, 1, 2]], "asks": []},
    ]
    payload = state.recover_from_commits(commits, trigger)
    assert state.valid is True
    assert state.sequence == 103
    assert payload["source"] == "mexc_depth_commits_recovery"
    assert payload["available_at_ms"] == 1790000003000
    assert payload["bids"][0][1] == "3"


def test_mexc_book_state_does_not_resume_if_commit_window_misses_gap():
    import pytest
    from atlas_edge.global_book_state import MexcBookState, BookSequenceError

    state = MexcBookState("BTC_USDT", depth=20)
    state.load_snapshot({
        "version": 100, "timestamp": 1790000000000,
        "bids": [[100, 1, 1]], "asks": [[101, 1, 1]],
    })
    trigger = {
        "channel": "push.depth", "symbol": "BTC_USDT", "ts": 1790000003000,
        "data": {"version": 103, "cts": 1790000003000, "bids": [], "asks": []},
    }
    with pytest.raises(BookSequenceError, match="mexc_gap"):
        state.apply_message(trigger)
    with pytest.raises(BookSequenceError, match="mexc_gap"):
        state.recover_from_commits([
            {"version": 102, "cts": None, "bids": [], "asks": [[101, 1, 2]]},
        ], trigger)
    assert state.valid is False