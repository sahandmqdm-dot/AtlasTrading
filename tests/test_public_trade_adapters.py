from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import patch

import pytest

from atlas.market_data.bitget import BitgetMarketDataError, BitgetMarketDataProvider
from atlas.market_data.bybit import BybitMarketDataError, BybitMarketDataProvider
from atlas.market_data.nobitex import NobitexMarketDataError, NobitexMarketDataProvider
from atlas.market_data.okx import OKXMarketDataError, OKXMarketDataProvider
from atlas.market_data.trade_integrity import audit_trade_events

NOW_MS = int(datetime.now(UTC).timestamp() * 1000)


def audit(rows):
    return audit_trade_events(
        rows,
        as_of=datetime.now(UTC),
        # NOW_MS is captured at module import; allow for the full suite runtime.
        # Dedicated temporal-integrity tests enforce the production staleness boundary.
        max_event_age_seconds=300,
    )


def test_bybit_recent_trades_normalize_chronologically_and_preserve_ids():
    provider = BybitMarketDataProvider("linear")
    payload = {
        "retCode": 0,
        "result": {
            "list": [
                {
                    "execId": "b2",
                    "symbol": "BTCUSDT",
                    "price": "101.25",
                    "size": "0.2",
                    "side": "Sell",
                    "time": str(NOW_MS - 1000),
                    "seq": "991",
                },
                {
                    "execId": "b1",
                    "symbol": "BTCUSDT",
                    "price": "100.25",
                    "size": "0.1",
                    "side": "Buy",
                    "time": str(NOW_MS - 2000),
                    "seq": "990",
                },
            ]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload) as mocked:
        rows = provider.fetch_public_trades("BTCUSDT", limit=2)
    assert mocked.call_args.args[0] == "/v5/market/recent-trade"
    assert mocked.call_args.args[1] == {"category": "linear", "symbol": "BTCUSDT", "limit": "2"}
    assert [row.trade_id for row in rows] == ["b1", "b2"]
    assert rows[0].price == Decimal("100.25")
    assert rows[0].raw_payload["execId"] == "b1"
    assert len(rows[0].raw_payload_hash) == 64
    assert audit(rows).state == "PASS"


def test_bybit_rejects_mismatched_symbol_and_invalid_limit():
    provider = BybitMarketDataProvider("spot")
    payload = {
        "retCode": 0,
        "result": {
            "list": [
                {
                    "execId": "1",
                    "symbol": "ETHUSDT",
                    "price": "1",
                    "size": "1",
                    "side": "Buy",
                    "time": str(NOW_MS),
                }
            ]
        },
    }
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(BybitMarketDataError, match="different instrument"):
            provider.fetch_public_trades("BTCUSDT")
    with pytest.raises(ValueError):
        provider.fetch_public_trades("BTCUSDT", limit=True)


def test_okx_recent_trades_normalize_swap_symbol():
    provider = OKXMarketDataProvider()
    payload = {
        "code": "0",
        "data": [
            {
                "instId": "BTC-USDT-SWAP",
                "tradeId": "o2",
                "px": "102",
                "sz": "3",
                "side": "sell",
                "ts": str(NOW_MS - 1000),
                "source": "0",
            },
            {
                "instId": "BTC-USDT-SWAP",
                "tradeId": "o1",
                "px": "101",
                "sz": "2",
                "side": "buy",
                "ts": str(NOW_MS - 2000),
                "source": "0",
            },
        ],
    }
    with patch.object(provider, "_get_json", return_value=payload) as mocked:
        rows = provider.fetch_public_trades("BTCUSDT", limit=2)
    assert mocked.call_args.args[0] == "/api/v5/market/trades"
    assert mocked.call_args.args[1] == {"instId": "BTC-USDT-SWAP", "limit": "2"}
    assert [row.trade_id for row in rows] == ["o1", "o2"]
    assert rows[0].instrument == "BTC-USDT-SWAP"
    assert audit(rows).state == "PASS"


def test_okx_rejects_wrong_instrument_and_bad_response_code():
    provider = OKXMarketDataProvider()
    with patch.object(
        provider,
        "_get_json",
        return_value={
            "code": "0",
            "data": [
                {
                    "instId": "ETH-USDT-SWAP",
                    "tradeId": "1",
                    "px": "1",
                    "sz": "1",
                    "side": "buy",
                    "ts": str(NOW_MS),
                }
            ],
        },
    ):
        with pytest.raises(OKXMarketDataError, match="different instrument"):
            provider.fetch_public_trades("BTCUSDT")
    with patch.object(provider, "_get_json", return_value={"code": "500", "data": []}):
        with pytest.raises(OKXMarketDataError, match="empty or malformed"):
            provider.fetch_public_trades("BTCUSDT")


def test_bitget_recent_public_fills_support_spot_and_futures_categories():
    provider = BitgetMarketDataProvider()
    payload = {
        "code": "00000",
        "data": [
            {
                "execId": "g2",
                "execLinkId": "x2",
                "price": "102",
                "size": "0.2",
                "side": "sell",
                "ts": str(NOW_MS - 1000),
                "isRPI": "no",
            },
            {
                "execId": "g1",
                "execLinkId": "x1",
                "price": "101",
                "size": "0.1",
                "side": "buy",
                "ts": str(NOW_MS - 2000),
                "isRPI": "yes",
            },
        ],
    }
    with patch.object(provider, "_get_json", return_value=payload) as mocked:
        rows = provider.fetch_public_trades("BTCUSDT", limit=2)
    assert mocked.call_args.args[0] == "/api/v3/market/fills"
    assert mocked.call_args.args[1] == {
        "category": "USDT-FUTURES",
        "symbol": "BTCUSDT",
        "limit": "2",
    }
    assert [row.trade_id for row in rows] == ["g1", "g2"]
    assert audit(rows).state == "PASS"


def test_bitget_rejects_malformed_trade_timestamp():
    provider = BitgetMarketDataProvider()
    payload = {
        "code": "00000",
        "data": [{"execId": "g1", "price": "101", "size": "0.1", "side": "buy", "ts": "bad"}],
    }
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(BitgetMarketDataError, match="timestamp"):
            provider.fetch_public_trades("BTCUSDT")


def test_nobitex_public_trades_keep_missing_exchange_id_unfabricated_and_fail_pit():
    provider = NobitexMarketDataProvider()
    payload = {
        "status": "ok",
        "trades": [
            {"time": NOW_MS - 1000, "price": "101", "volume": "0.2", "type": "sell"},
            {"time": NOW_MS - 2000, "price": "100", "volume": "0.1", "type": "buy"},
        ],
    }
    with patch.object(provider, "_get_json", return_value=payload) as mocked:
        rows = provider.fetch_public_trades("BTCIRT")
    assert mocked.call_args.args[0] == "/v2/trades/BTCIRT"
    assert [row.trade_id for row in rows] == [None, None]
    assert [row.price for row in rows] == [Decimal("100"), Decimal("101")]
    assert rows[0].raw_payload["type"] == "buy"
    assert audit(rows).state == "BLOCKED"


def test_nobitex_zero_volume_is_preserved_but_fails_quality_audit():
    provider = NobitexMarketDataProvider()
    payload = {
        "status": "ok",
        "trades": [{"time": NOW_MS - 1000, "price": "101", "volume": "0", "type": "sell"}],
    }
    with patch.object(provider, "_get_json", return_value=payload):
        rows = provider.fetch_public_trades("BTCIRT")
    assert rows[0].quantity == Decimal("0")
    assert audit(rows).state == "BLOCKED"


@pytest.mark.parametrize(
    "provider,symbol",
    [
        (BybitMarketDataProvider("spot"), "BTCUSDT"),
        (OKXMarketDataProvider(), "BTCUSDT"),
        (BitgetMarketDataProvider(), "BTCUSDT"),
        (NobitexMarketDataProvider(), "BTCIRT"),
    ],
)
def test_empty_provider_trade_history_is_rejected(provider, symbol):
    if isinstance(provider, BybitMarketDataProvider):
        payload = {"retCode": 0, "result": {"list": []}}
    elif isinstance(provider, OKXMarketDataProvider):
        payload = {"code": "0", "data": []}
    elif isinstance(provider, BitgetMarketDataProvider):
        payload = {"code": "00000", "data": []}
    else:
        payload = {"status": "ok", "trades": []}
    with patch.object(provider, "_get_json", return_value=payload):
        with pytest.raises(
            (
                BybitMarketDataError,
                OKXMarketDataError,
                BitgetMarketDataError,
                NobitexMarketDataError,
            ),
            match="empty",
        ):
            provider.fetch_public_trades(symbol)
