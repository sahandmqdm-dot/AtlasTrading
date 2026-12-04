from datetime import UTC, datetime, timedelta

import pytest

from atlas.market_data.price_engine import MarketQuote, compare_market_quotes

NOW = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)


def quote(
    exchange,
    price,
    *,
    symbol="BTCUSDT",
    base="BTC",
    quote="USDT",
    market="linear",
    age=2,
    kind="last",
):
    return MarketQuote(
        exchange, symbol, base, quote, market, price, NOW - timedelta(seconds=age), kind
    )


def test_two_equivalent_fresh_quotes_are_comparable():
    result = compare_market_quotes([quote("bybit", 100), quote("okx", 101)], now=NOW)
    assert result.status == "COMPARABLE"
    assert result.reference_price == 100.5
    assert result.quote_count == 2


def test_quote_currency_mismatch_excluded_not_converted():
    result = compare_market_quotes(
        [
            quote("nobitex", 1_000_000, symbol="BTCIRT", quote="RLS", market="spot"),
            quote("bybit", 100, market="spot"),
        ],
        now=NOW,
    )
    assert result.status == "INSUFFICIENT_SOURCES"
    assert result.reference_price is None
    assert result.excluded[0][1] == "QUOTE_UNIT_MISMATCH"


def test_spot_and_linear_are_not_compared():
    result = compare_market_quotes([quote("one", 100, market="spot"), quote("two", 101)], now=NOW)
    assert result.status == "INSUFFICIENT_SOURCES"
    assert result.excluded[0][1] == "MARKET_TYPE_MISMATCH"


def test_stale_quote_excluded():
    result = compare_market_quotes([quote("bybit", 100, age=2), quote("okx", 101, age=60)], now=NOW)
    assert result.status == "STALE_DATA"
    assert result.quote_count == 1


def test_large_price_dispersion_warns():
    result = compare_market_quotes([quote("a", 100), quote("b", 110)], now=NOW, max_deviation_pct=2)
    assert result.status == "PRICE_DISPERSION_HIGH"


def test_duplicate_exchange_excluded():
    result = compare_market_quotes([quote("bybit", 100), quote("BYBIT", 101)], now=NOW)
    assert result.quote_count == 1
    assert result.excluded[0][1] == "DUPLICATE_EXCHANGE"


def test_invalid_quote_rejected():
    with pytest.raises(ValueError):
        quote("x", 0)


def test_naive_timestamp_rejected():
    with pytest.raises(ValueError):
        MarketQuote("x", "BTCUSDT", "BTC", "USDT", "linear", 100, datetime(2026, 11, 27), "last")


@pytest.mark.parametrize(
    "field,value",
    [
        ("exchange", 123),
        ("symbol", None),
        ("base_currency", ""),
        ("quote_currency", 7),
        ("market_type", False),
        ("price_kind", None),
    ],
)
def test_quote_rejects_invalid_string_metadata(field, value):
    args = {
        "exchange": "bybit",
        "symbol": "BTCUSDT",
        "base_currency": "BTC",
        "quote_currency": "USDT",
        "market_type": "linear",
        "price": 100,
        "timestamp": NOW,
        "price_kind": "last",
    }
    args[field] = value
    with pytest.raises(ValueError):
        MarketQuote(**args)


@pytest.mark.parametrize("bad_price", [True, "100", float("nan"), float("inf")])
def test_quote_rejects_non_numeric_or_non_finite_price(bad_price):
    with pytest.raises(ValueError):
        quote("exchange", bad_price)


def test_comparison_rejects_non_quote_rows_and_boolean_age():
    with pytest.raises(ValueError, match="MarketQuote"):
        compare_market_quotes([quote("bybit", 100), object()], now=NOW)
    with pytest.raises(ValueError, match="max_age_seconds"):
        compare_market_quotes([quote("bybit", 100)], now=NOW, max_age_seconds=True)
