import pytest

from atlas.market_data.market_context import MarketContext, MarketMode


def test_futures_context_has_derivatives_capabilities():
    ctx = MarketContext.create("futures_usdt", "btcusdt")
    assert ctx.mode is MarketMode.FUTURES_USDT
    assert (ctx.base, ctx.quote, ctx.market_type) == ("BTC", "USDT", "linear_perpetual")
    assert ctx.supports_mark_price and ctx.supports_funding
    assert ctx.supports_open_interest and ctx.supports_derivatives_risk
    assert not ctx.supports_spot_ohlcv


@pytest.mark.parametrize("mode,symbol,quote", [
    ("spot_irt", "BTCIRT", "IRT"),
    ("spot_usdt", "ETHUSDT", "USDT"),
])
def test_spot_context_never_claims_derivatives_capabilities(mode, symbol, quote):
    ctx = MarketContext.create(mode, symbol)
    assert ctx.is_spot
    assert ctx.quote == quote
    assert not ctx.supports_mark_price
    assert not ctx.supports_funding
    assert not ctx.supports_open_interest
    assert not ctx.supports_derivatives_risk
    assert ctx.supports_spot_ohlcv and ctx.supports_spot_ticker and ctx.supports_order_book


@pytest.mark.parametrize("mode,symbol", [
    ("futures_usdt", "BTCIRT"),
    ("spot_irt", "BTCUSDT"),
    ("spot_usdt", "BTCIRT"),
    ("unknown", "BTCUSDT"),
    ("futures_usdt", "BTC"),
    ("spot_irt", "../BTCIRT"),
    ("spot_irt", ""),
])
def test_invalid_mode_symbol_combinations_fail_closed(mode, symbol):
    with pytest.raises(ValueError):
        MarketContext.create(mode, symbol)


def test_context_serialization_is_explicit_and_json_friendly():
    payload = MarketContext.create(MarketMode.SPOT_IRT, "BTCIRT").as_dict()
    assert payload["market_type"] == "spot"
    assert payload["provider_scope"] == ["nobitex", "ramzinex"]
    assert payload["capabilities"]["spot_ohlcv"] is True
    assert payload["capabilities"]["spot_ticker"] is True
    assert payload["capabilities"]["order_book"] is True
    assert payload["capabilities"]["mark_price"] is False
    assert payload["capabilities"]["funding"] is False
    assert payload["capabilities"]["open_interest"] is False
    assert payload["capabilities"]["derivatives_risk"] is False
    assert payload["provider_routes"]["spot_ohlcv"] == ["nobitex"]
    assert payload["provider_routes"]["spot_ticker"] == ["nobitex"]
    assert payload["provider_routes"]["spot_market_pairs_snapshot"] == ["ramzinex"]
    assert payload["provider_routes"]["order_book"] == ["nobitex"]


def test_spot_usdt_provider_scope_is_nobitex_only():
    ctx = MarketContext.create("SPOT_USDT", "BTCUSDT")
    assert ctx.provider_scope == ("nobitex",)
    assert dict(ctx.provider_routes)["spot_market_pairs_snapshot"] == ()


def test_ramzinex_market_pairs_snapshot_is_not_mislabeled_as_ticker_method():
    ctx = MarketContext.create("SPOT_IRT", "BTCIRT")
    routes = dict(ctx.provider_routes)
    assert routes["spot_ticker"] == ("nobitex",)
    assert routes["spot_market_pairs_snapshot"] == ("ramzinex",)
    assert routes["spot_ohlcv"] == ("nobitex",)
    assert routes["order_book"] == ("nobitex",)
