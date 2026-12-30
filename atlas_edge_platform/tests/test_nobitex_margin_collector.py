import time
from decimal import Decimal

from atlas_edge.adapters.centrifugo import NobitexCentrifugoPlan
from atlas_edge.domain import utc_now
from atlas_edge.nobitex_margin_collector import (
    DEFAULT_SYMBOLS,
    NobitexMarginCollector,
    dec,
    decode_ws_messages,
    is_centrifugo_ping,
    iso_ms,
    spread_bps,
)


def test_decode_ws_messages_handles_concatenated_json_objects():
    raw = '{"id":1,"result":{}} {"push":{"channel":"public:trades-BTCUSDT"}}'
    assert decode_ws_messages(raw) == [
        {"id": 1, "result": {}},
        {"push": {"channel": "public:trades-BTCUSDT"}},
    ]


def test_decode_ws_messages_accepts_bytes_and_whitespace():
    assert decode_ws_messages(b'  {"ping":1}  {"id":2}  ') == [{"ping": 1}, {"id": 2}]


def test_decode_ws_messages_rejects_malformed_trailing_data():
    import json

    try:
        decode_ws_messages('{"id":1} trailing')
    except json.JSONDecodeError:
        pass
    else:
        raise AssertionError("malformed trailing data should be rejected")


def test_default_universe_is_six_margin_markets():
    assert DEFAULT_SYMBOLS == ("BTCUSDT", "ETHUSDT", "ZECUSDT", "SOLUSDT", "XRPUSDT", "NEARUSDT")


def test_spread_bps_uses_mid_price():
    assert Decimal(spread_bps("100", "100.1")).quantize(Decimal("0.01")) == Decimal("10.00")


def test_spread_bps_rejects_crossed_or_invalid_book():
    assert spread_bps("100", "99") is None
    assert spread_bps("0", "100") is None


def test_decimal_rejects_non_finite_values():
    assert dec("1.25") == Decimal("1.25")
    try:
        dec("NaN")
    except ValueError:
        pass
    else:
        raise AssertionError("non-finite decimal should be rejected")


def test_iso_ms_is_utc_aware():
    value = iso_ms(1797868388972)
    assert value.endswith("+00:00")


def test_public_trade_channel_plan():
    spec = NobitexCentrifugoPlan.trades("ZECUSDT")
    assert spec.channel == "public:trades-ZECUSDT"
    assert spec.public_only is True
    assert spec.initial_snapshot_required is False


def test_trade_event_uses_exchange_time_and_public_source(tmp_path):
    collector = NobitexMarginCollector(tmp_path / "events.sqlite3", symbols=("BTCUSDT",))
    ts = int(time.time() * 1000)
    event = collector._build_trade_event(
        "BTCUSDT",
        {"time": ts, "price": "100.000", "volume": "0.0100", "type": "buy"},
        utc_now(),
    )
    assert event is not None
    assert event.source == "nobitex.public.trades.v1"
    assert event.exchange_ts_ms == ts
    assert event.payload_json.find('"price":"100"') >= 0
    assert event.payload_json.find('"volume_base":"0.01"') >= 0
    import hashlib
    import json

    raw = {"time": ts, "price": "100.000", "volume": "0.0100", "type": "buy"}
    canonical = json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert event.raw_payload_hash == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert event.clock_authority_evidence_id


def test_orderbook_event_hashes_original_nobitex_payload(tmp_path):
    import asyncio
    import hashlib
    import json

    collector = NobitexMarginCollector(tmp_path / "events.sqlite3", symbols=("BTCUSDT",))
    ts = int(time.time() * 1000)
    raw = {
        "bids": [["100.00", "1.25"], ["99.50", "2"]],
        "asks": [["101.00", "1.5"], ["101.50", "2"]],
        "lastUpdate": ts,
        "lastTradePrice": "100.5",
    }

    async def fake_get(path):
        assert path == "/v3/orderbook/all"
        return {"BTCUSDT": raw}

    captured = []

    def fake_append_many(events, timeout_ms):
        captured.extend(events)
        return [{"accepted": True, "duplicate": False} for _ in events]

    collector.get = fake_get
    collector.store.append_many = fake_append_many
    asyncio.run(collector.poll_orderbooks())
    assert len(captured) == 1
    canonical = json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert captured[0].raw_payload_hash == hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_trade_event_rejects_zero_volume(tmp_path):
    collector = NobitexMarginCollector(tmp_path / "events.sqlite3", symbols=("BTCUSDT",))
    ts = int(time.time() * 1000)
    event = collector._build_trade_event(
        "BTCUSDT",
        {"time": ts, "price": "100", "volume": "0", "type": "buy"},
        utc_now(),
    )
    assert event is None


def test_centrifugo_empty_object_is_application_ping():
    assert is_centrifugo_ping({}) is True
    assert is_centrifugo_ping({"ping": 1}) is True
    assert is_centrifugo_ping({"push": {"channel": "public:trades-BTCUSDT"}}) is False


def test_metadata_snapshots_are_reemitted_after_ack_purge(tmp_path):
    import asyncio
    import json

    collector = NobitexMarginCollector(tmp_path / "events.sqlite3")
    markets = {
        "BTCUSDT": {"buyEnabled": True, "sellEnabled": True},
        "ETHUSDT": {"buyEnabled": True, "sellEnabled": True},
        "SOLUSDT": {"buyEnabled": True, "sellEnabled": True},
    }
    pools = {"btc": {"id": 1}, "eth": {"id": 2}, "sol": {"id": 3}}

    async def fake_get(path):
        if path == "/margin/markets/list":
            return {"markets": markets}
        if path == "/liquidity-pools/list":
            return {"pools": pools}
        raise AssertionError(f"unexpected endpoint: {path}")

    calls = []

    def fake_append_many(events, timeout_ms):
        calls.append(list(events))
        return [{"accepted": True, "duplicate": False} for _ in events]

    collector.get = fake_get
    collector.store.append_many = fake_append_many

    async def run_twice():
        await collector.refresh_metadata()
        await collector.refresh_metadata()

    asyncio.run(run_twice())

    assert len(calls) == 2
    assert all(len(batch) == len(DEFAULT_SYMBOLS) for batch in calls)
    assert all(event.raw_payload_hash for event in calls[0])
    assert all(event.clock_authority_evidence_id for event in calls[0])
    for batch in calls:
        by_symbol = {event.symbol: json.loads(event.payload_json) for event in batch}
        assert set(by_symbol) == set(DEFAULT_SYMBOLS)
        assert by_symbol["BTCUSDT"]["margin_market_found"] is True
        assert by_symbol["ZECUSDT"]["margin_market_found"] is False
        assert by_symbol["XRPUSDT"]["margin_market_found"] is False
        assert by_symbol["NEARUSDT"]["margin_market_found"] is False
