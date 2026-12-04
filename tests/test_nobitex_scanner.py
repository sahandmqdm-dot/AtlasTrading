from atlas.market_data.nobitex import NobitexMarketDataProvider
from atlas.market_data.nobitex_scanner import scan_nobitex_spot_markets


def test_fetch_market_stats_uses_single_response_and_normalizes_quote_units():
    instance = NobitexMarketDataProvider()
    calls = []

    def fake_get(path, params=None):
        calls.append((path, params))
        return {
            "status": "ok",
            "stats": {
                "global": {},
                "btc-rls": {
                    "latest": "1000",
                    "bestBuy": "990",
                    "bestSell": "1010",
                    "dayLow": "900",
                    "dayChange": "2.5",
                    "volumeSrc": "3",
                    "volumeDst": "3000",
                    "isClosed": False,
                },
                "eth-usdt": {
                    "latest": "2000",
                    "bestBuy": "1990",
                    "bestSell": "2010",
                    "dayLow": "1900",
                    "dayChange": "-1",
                    "volumeSrc": "4",
                    "volumeDst": "8000",
                    "isClosed": False,
                },
                "bad-usdt": {"latest": "NaN"},
            },
        }

    instance._get_json = fake_get
    rows = instance.fetch_market_stats()
    assert len(rows) == 2
    assert rows[0]["symbol"] == "BTCIRT"
    assert rows[0]["quote_currency"] == "RLS"
    assert rows[1]["symbol"] == "ETHUSDT"
    assert rows[1]["quote_currency"] == "USDT"
    assert len(calls) == 1
    assert calls[0] == ("/market/stats", None)


def test_scanner_ranks_markets_and_never_cross_compares_quote_turnover():
    class FakeProvider:
        def fetch_market_stats(self):
            return [
                {
                    "symbol": "AAAIRT",
                    "base_currency": "AAA",
                    "quote_currency": "RLS",
                    "price_unit": "RLS",
                    "last_price": 100,
                    "best_bid": 99.9,
                    "best_ask": 100.1,
                    "day_change_pct": 4,
                    "volume_base": 10,
                    "volume_quote": 1_000_000,
                    "is_closed": False,
                },
                {
                    "symbol": "BBBIRT",
                    "base_currency": "BBB",
                    "quote_currency": "RLS",
                    "price_unit": "RLS",
                    "last_price": 100,
                    "best_bid": 99,
                    "best_ask": 101,
                    "day_change_pct": -2,
                    "volume_base": 20,
                    "volume_quote": 100_000,
                    "is_closed": False,
                },
                {
                    "symbol": "CCCUSDT",
                    "base_currency": "CCC",
                    "quote_currency": "USDT",
                    "price_unit": "USDT",
                    "last_price": 1,
                    "best_bid": 0.999,
                    "best_ask": 1.001,
                    "day_change_pct": 0.1,
                    "volume_base": 500,
                    "volume_quote": 500,
                    "is_closed": False,
                },
            ]

    results = scan_nobitex_spot_markets(FakeProvider())
    assert len(results) == 3
    by_symbol = {item.symbol: item for item in results}
    assert by_symbol["AAAIRT"].score > by_symbol["BBBIRT"].score
    assert by_symbol["AAAIRT"].trend == "BULLISH"
    assert by_symbol["BBBIRT"].trend == "BEARISH"
    assert by_symbol["CCCUSDT"].quote_currency == "USDT"
    assert by_symbol["CCCUSDT"].price_unit == "USDT"


def test_scanner_filters_closed_illiquid_and_wide_spread_markets():
    class FakeProvider:
        def fetch_market_stats(self):
            common = {
                "base_currency": "AAA",
                "quote_currency": "USDT",
                "price_unit": "USDT",
                "last_price": 1,
                "best_bid": 1,
                "best_ask": 1.01,
                "day_change_pct": 1,
                "volume_base": 10,
                "volume_quote": 100,
            }
            return [
                {"symbol": "CLOSEDUSDT", **common, "is_closed": True},
                {"symbol": "WIDEUSDT", **{**common, "best_bid": 0.8}, "is_closed": False},
                {"symbol": "LOWUSDT", **common, "is_closed": False},
            ]

    assert scan_nobitex_spot_markets(FakeProvider(), min_quote_volume=200, max_spread_pct=1) == []
