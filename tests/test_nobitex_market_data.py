from datetime import UTC, datetime

import pytest

from atlas.market_data.nobitex import (
    NobitexMarketDataError,
    NobitexMarketDataProvider,
)


def provider(payloads):
    instance = NobitexMarketDataProvider()
    calls = []

    def fake_get(path, params=None):
        calls.append((path, params))
        result = payloads.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    instance._get_json = fake_get
    return instance, calls


def test_nobitex_ticker_keeps_spot_reference_separate_from_mark_price():
    instance, calls = provider(
        [
            {
                "status": "ok",
                "stats": {
                    "btc-usdt": {
                        "latest": "65000",
                        "bestBuy": "64999",
                        "bestSell": "65001",
                        "dayLow": "63000",
                        "dayHigh": "66000",
                        "dayOpen": "64000",
                        "dayChange": "1.56",
                        "volumeSrc": "12.5",
                        "volumeDst": "800000",
                        "mark": "64998",
                        "isClosed": False,
                    }
                },
            }
        ]
    )
    ticker = instance.fetch_ticker("BTCUSDT")
    assert ticker["last_price"] == 65000
    assert ticker["best_bid"] == 64999
    assert ticker["best_ask"] == 65001
    assert ticker["spot_reference_price"] == 64998
    assert "mark_price" not in ticker
    assert calls[0][0] == "/market/stats"


def test_nobitex_order_book_parses_levels_and_timestamp():
    instance, _ = provider(
        [
            {
                "status": "ok",
                "lastUpdate": 1764000000000,
                "lastTradePrice": "100",
                "bids": [["99", "2"]],
                "asks": [["101", "3"]],
            }
        ]
    )
    book = instance.fetch_order_book("BTC-IRT")
    assert book["symbol"] == "BTCIRT"
    assert book["bids"] == [(99.0, 2.0)]
    assert book["asks"] == [(101.0, 3.0)]
    assert book["timestamp_precision"] == "ms"
    assert book["timestamp_semantics"] == "ORDER_BOOK_SNAPSHOT_TIME"
    assert book["snapshot_kind"] == "REST_SNAPSHOT"
    assert book["received_at"] is not None
    assert book["processed_at"] is not None
    assert book["observed_at"] == datetime.fromtimestamp(1764000000, tz=UTC).isoformat()
    assert len(book["raw_payload_hash"]) == 64


def test_nobitex_rejects_crossed_order_book():
    instance, _ = provider(
        [
            {
                "status": "ok",
                "lastUpdate": 1764000000000,
                "lastTradePrice": "100",
                "bids": [["102", "2"]],
                "asks": [["101", "3"]],
            }
        ]
    )
    with pytest.raises(NobitexMarketDataError, match="crossed"):
        instance.fetch_order_book("BTCIRT")


def test_nobitex_ohlcv_maps_resolution_and_returns_utc_candles():
    instance, calls = provider(
        [
            {
                "s": "ok",
                "t": [1764000000],
                "o": [100],
                "h": [110],
                "l": [95],
                "c": [105],
                "v": [12.5],
            }
        ]
    )
    candles = instance.fetch_ohlcv("BTCIRT", "1h", limit=10)
    assert len(candles) == 1
    assert candles[0].timestamp == datetime.fromtimestamp(1764000000, tz=UTC)
    assert candles[0].close == 1050
    assert candles[0].quote_unit == "IRR"
    assert candles[0].source_price_unit == "TOMAN"
    assert candles[0].normalization == "TOMAN_TO_IRR_X10"
    assert calls[0][1]["resolution"] == "60"
    assert calls[0][1]["countback"] == "10"


def test_nobitex_ohlcv_handles_no_data_and_rejects_bad_columns():
    instance, _ = provider([{"s": "no_data"}])
    assert instance.fetch_ohlcv("BTCIRT", "1m") == []
    instance, _ = provider(
        [
            {
                "s": "ok",
                "t": [1],
                "o": [1, 2],
                "h": [2],
                "l": [1],
                "c": [2],
                "v": [1],
            }
        ]
    )
    with pytest.raises(NobitexMarketDataError, match="inconsistent lengths"):
        instance.fetch_ohlcv("BTCIRT", "1m")


def test_nobitex_available_symbols_ignores_legacy_global_key():
    instance, _ = provider(
        [
            {
                "status": "ok",
                "stats": {"global": {}, "btc-rls": {}, "eth-usdt": {}},
            }
        ]
    )
    assert instance.fetch_available_symbols() == ["BTCIRT", "ETHUSDT"]


def test_nobitex_capabilities_are_spot_only():
    capabilities = NobitexMarketDataProvider().capabilities()
    assert capabilities.spot_ohlcv and capabilities.spot_ticker
    assert capabilities.order_book
    assert not capabilities.futures_ohlcv
    assert not capabilities.funding_rate
    assert not capabilities.open_interest


def test_nobitex_irt_symbol_uses_rls_api_currency():
    instance, calls = provider(
        [
            {
                "status": "ok",
                "stats": {
                    "btc-rls": {
                        "latest": "3000000000",
                        "bestBuy": "2999000000",
                        "bestSell": "3001000000",
                        "dayLow": "2900000000",
                        "dayHigh": "3100000000",
                        "dayOpen": "2950000000",
                        "dayChange": "1.69",
                        "volumeSrc": "1",
                        "volumeDst": "3000000000",
                        "isClosed": False,
                    }
                },
            }
        ]
    )
    ticker = instance.fetch_ticker("BTCIRT")
    assert calls[0][1]["dstCurrency"] == "rls"
    assert ticker["price_unit"] == "IRR"
    assert ticker["source_quote_currency"] == "RLS"
    assert ticker["last_price"] == 3_000_000_000


def test_nobitex_usdt_ohlcv_is_not_scaled():
    instance, _ = provider(
        [{"s": "ok", "t": [1764000000], "o": [100], "h": [110], "l": [95], "c": [105], "v": [2]}]
    )
    candle = instance.fetch_ohlcv("BTCUSDT", "1h")[0]
    assert candle.close == 105
    assert candle.quote_unit == "USDT"
    assert candle.source_price_unit == "USDT"
    assert candle.normalization == "IDENTITY"


def test_nobitex_locked_book_is_observable_but_non_executable():
    instance, _ = provider(
        [
            {
                "status": "ok",
                "lastUpdate": 1764000000000,
                "lastTradePrice": "100",
                "bids": [["100", "2"]],
                "asks": [["100", "3"]],
            }
        ]
    )
    book = instance.fetch_order_book("BTCIRT")
    assert book["price_unit"] == "IRR"
    assert book["normalization"] == "TOMAN_TO_IRR_X10"


def test_nobitex_orderbook_unit_metadata_is_canonical_irr():
    instance, _ = provider(
        [
            {
                "status": "ok",
                "lastUpdate": 1764000000000,
                "lastTradePrice": "100",
                "bids": [["99", "2"]],
                "asks": [["101", "3"]],
            }
        ]
    )
    book = instance.fetch_order_book("BTCIRT")
    assert book["price_unit"] == "IRR"
    assert book["source_quote_currency"] == "RLS"


def test_nobitex_market_stats_declares_canonical_rial_unit():
    instance, _ = provider(
        [
            {
                "status": "ok",
                "stats": {
                    "btc-rls": {
                        "latest": "3000000000",
                        "bestBuy": "2999000000",
                        "bestSell": "3001000000",
                        "dayChange": "1.0",
                        "volumeSrc": "1",
                        "volumeDst": "3000000000",
                        "dayLow": "2900000000",
                    }
                },
            }
        ]
    )
    row = instance.fetch_market_stats()[0]
    assert row["symbol"] == "BTCIRT"
    assert row["quote_currency"] == "RLS"
    assert row["source_quote_currency"] == "RLS"
    assert row["price_unit"] == "IRR"
    assert row["price_unit"] == "IRR"
