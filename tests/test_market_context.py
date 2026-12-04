import pytest

from atlas.market_data.market_context import MarketContext, MarketMode


def test_futures_context_exposes_derivatives_capabilities():
    context = MarketContext.create(MarketMode.FUTURES_USDT, "BTCUSDT")
    assert context.market_type == "linear_perpetual"
    assert context.supports_mark_price
    assert context.supports_funding
    assert context.supports_open_interest
    assert context.supports_derivatives_risk


@pytest.mark.parametrize(("mode", "symbol", "quote"), [
    ("SPOT_IRT", "BTCIRT", "IRT"),
    ("SPOT_USDT", "BTCUSDT", "USDT"),
])
def test_spot_context_disables_derivatives(mode, symbol, quote):
    context = MarketContext.create(mode, symbol)
    assert context.is_spot
    assert context.quote == quote
    assert not context.supports_mark_price
    assert not context.supports_funding
    assert not context.supports_open_interest
    assert not context.supports_derivatives_risk


@pytest.mark.parametrize("mode", ["", "UNKNOWN"])
def test_unknown_mode_is_rejected(mode):
    with pytest.raises(ValueError, match="Unsupported market mode"):
        MarketContext.create(mode, "BTCUSDT")


@pytest.mark.parametrize("symbol", ["", "BTC", "BTCUSD", "BTC USDT", "BTCUSDT!"])
def test_invalid_or_mismatched_symbols_are_rejected(symbol):
    with pytest.raises(ValueError):
        MarketContext.create("FUTURES_USDT", symbol)


def test_symbol_separators_are_normalized():
    context = MarketContext.create("SPOT_USDT", "btc/usdt")
    assert context.symbol == "BTCUSDT"
    assert context.base == "BTC"


def test_serialized_context_is_explicit_and_json_friendly():
    payload = MarketContext.create("SPOT_IRT", "BTCIRT").as_dict()
    assert payload["mode"] == "SPOT_IRT"
    assert payload["capabilities"]["derivatives_risk"] is False
    assert payload["provider_scope"] == ["nobitex", "ramzinex"]


def test_context_is_immutable():
    context = MarketContext.create("FUTURES_USDT", "BTCUSDT")
    with pytest.raises((AttributeError, TypeError)):
        context.symbol = "ETHUSDT"
