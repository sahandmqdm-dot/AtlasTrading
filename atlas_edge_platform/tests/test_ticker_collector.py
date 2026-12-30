from datetime import datetime, timezone
import pytest

from atlas_edge.ticker_collector import (
    TickerUniverseCollector, _as_ms, _decimal, _http_date_ms, _ticker_payload
)


def test_timestamp_conversion_supports_seconds_millis_and_nanoseconds():
    assert _as_ms("1797805730") == 1797805730000
    assert _as_ms("1797805730123") == 1797805730123
    assert _as_ms("1797805730123000000") == 1797805730123


def test_decimal_normalization_preserves_exact_string_values():
    assert _decimal("100.0000") == "100"
    assert _decimal("0.00001000") == "0.00001"
    assert _decimal("NaN") is None
    assert _decimal("0", positive=True) is None


def test_http_date_conversion_is_timezone_aware():
    value = _http_date_ms("Mon, 21 Dec 2026 00:00:00 GMT")
    assert value == int(datetime(2026,12,21,tzinfo=timezone.utc).timestamp()*1000)


def test_mexc_ticker_normalization_keeps_last_trade_clock_separate():
    row={
        "symbol":"BTC_USDT","lastPrice":"88000","bid1":"87999",
        "ask1":"88001","fairPrice":"88000.5","indexPrice":"87998",
        "fundingRate":"0.0001","holdVol":"123","volume24":"456",
        "amount24":"789","timestamp":1797805730123,
    }
    payload=_ticker_payload("mexc",row)
    assert payload["last_price"]=="88000"
    assert payload["bid_price"]=="87999"
    assert payload["ask_price"]=="88001"
    assert payload["mark_price"]=="88000.5"
    assert payload["index_price"]=="87998"
    assert payload["last_trade_ts_ms"]==1797805730123


def test_kucoin_contract_and_ticker_rows_are_joined_into_common_payload():
    contract={
        "symbol":"XBTUSDTM","markPrice":"88000.5","indexPrice":"87998",
        "fundingFeeRate":"0.0001","predictedFundingFeeRate":"0.0002",
        "openInterest":"123","turnoverOf24h":"456","volumeOf24h":"789",
        "nextFundingRateDateTime":1797810000000,
    }
    ticker={
        "symbol":"XBTUSDTM","price":"88000","bestBidPrice":"87999",
        "bestAskPrice":"88001","bestBidSize":"2","bestAskSize":"3",
        "ts":1797805730123000000,"sequence":123456,
    }
    payload=_ticker_payload("kucoin",contract,ticker)
    assert payload["last_price"]=="88000"
    assert payload["bid_price"]=="87999"
    assert payload["ask_price"]=="88001"
    assert payload["mark_price"]=="88000.5"
    assert payload["open_interest"]=="123"
    assert payload["last_trade_ts_ms"]==1797805730123


def test_collector_fails_closed_if_one_catalog_symbol_is_missing(tmp_path):
    collector=TickerUniverseCollector(
        catalog_path=tmp_path/"unused.sqlite3",
        database_path=tmp_path/"events.sqlite3",
        limit_per_venue=1, interval_seconds=5,duration_seconds=1,
    )
    collector.catalog={"gate":["BTC_USDT"]}
    record={
        "symbol":"ETH_USDT","row":{"contract":"ETH_USDT"},
        "ticker_row":{"contract":"ETH_USDT"},"available_ms":1797805730123,
        "received_at":"2026-12-21T00:00:00+00:00",
        "source":"gate_rest_futures_tickers","sequence":None,
    }
    with pytest.raises(Exception,match="ticker_coverage_incomplete"):
        collector._events_from_venue("gate",[record],{"raw_rows":1})



def test_gate_ticker_normalization_separates_contract_base_and_quote_volumes():
    row = {
        "contract": "BTC_USDT",
        "last": "45937.3",
        "highest_bid": "45901.1",
        "lowest_ask": "45901.2",
        "highest_size": "1307",
        "lowest_size": "8290",
        "volume_24h": "604602862",
        "volume_24h_base": "60460",
        "volume_24h_quote": "2816171016",
        "volume_24h_settle": "2816171016",
        "mark_price": "45936.7",
        "index_price": "45945.95",
        "funding_rate": "0.0000488",
        "total_size": "710588506",
        "cur_time": 1797806948708,
    }
    payload = _ticker_payload("gate", row)
    assert payload["volume_24h"] == "60460"
    assert payload["quote_volume_24h"] == "2816171016"
    assert payload["turnover_24h"] == "2816171016"
    assert payload["best_bid_size"] == "1307"
    assert payload["best_ask_size"] == "8290"