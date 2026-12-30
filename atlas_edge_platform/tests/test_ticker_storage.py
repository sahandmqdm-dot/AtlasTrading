import json
from datetime import datetime, timedelta, timezone
from dataclasses import replace

from atlas_edge.domain import EventKind, MarketEvent, MarketType
from atlas_edge.storage import EventStore


def ticker(symbol="BTCUSDT", *, payload=None, offset_ms=0):
    now=datetime.now(timezone.utc)+timedelta(milliseconds=offset_ms)
    ts=int(now.timestamp()*1000)
    values=payload or {
        "last_price":"100","bid_price":"99.9","ask_price":"100.1",
        "mark_price":"100","index_price":"99.8","funding_rate":"0.0001",
        "open_interest":"1000","turnover_24h":"100000",
    }
    return MarketEvent.create(
        venue="bitget",symbol=symbol,market_type=MarketType.PERPETUAL,
        kind=EventKind.TICKER,payload=values,exchange_ts_ms=ts,
        source="rest_all_tickers",
        observed_at=now.isoformat(timespec="milliseconds"),
        available_at=now.isoformat(timespec="milliseconds"),
    )


def test_ticker_snapshot_first_write_and_unchanged_state_does_not_grow_history(tmp_path):
    store=EventStore(tmp_path/"ticker-state.sqlite3")
    first=ticker()
    result1=store.append_ticker_snapshots([first])
    assert result1["state_updated"]==1
    assert result1["events_inserted"]==1
    assert result1["unchanged"]==0

    second=ticker(offset_ms=250)
    result2=store.append_ticker_snapshots([second])
    assert result2["state_updated"]==1
    assert result2["events_inserted"]==0
    assert result2["unchanged"]==1

    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM market_events WHERE kind='TICKER'").fetchone()[0]==1
        state=db.execute("SELECT payload_hash,available_at,last_change_received_at,updated_at FROM ticker_state").fetchone()
        assert state["available_at"]==second.available_at
        assert state["updated_at"]==second.received_at
        assert state["last_change_received_at"]==first.received_at


def test_ticker_snapshot_value_change_appends_new_history(tmp_path):
    store=EventStore(tmp_path/"ticker-change.sqlite3")
    store.append_ticker_snapshots([ticker()])
    changed_payload={
        "last_price":"101","bid_price":"100.9","ask_price":"101.1",
        "mark_price":"101","index_price":"100.8","funding_rate":"0.0002",
        "open_interest":"1100","turnover_24h":"101000",
    }
    result=store.append_ticker_snapshots([ticker(offset_ms=300,payload=changed_payload)])
    assert result["events_inserted"]==1
    assert result["unchanged"]==0
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM market_events WHERE kind='TICKER'").fetchone()[0]==2
        assert db.execute("SELECT payload_json FROM ticker_state").fetchone()[0]==json.dumps(changed_payload,sort_keys=True,separators=(",",":"))


def test_ticker_snapshot_stale_or_crossed_is_rejected_and_not_upserted(tmp_path):
    store=EventStore(tmp_path/"ticker-invalid.sqlite3")
    stale=ticker(offset_ms=-10000)
    result=store.append_ticker_snapshots([stale],max_age_ms=100)
    assert result["rejected"]==1
    assert result["reasons"]["STALE_EVENT"]==1

    crossed=ticker(offset_ms=100,payload={
        "last_price":"100","bid_price":"101","ask_price":"100",
        "mark_price":"100","index_price":"100",
    })
    result2=store.append_ticker_snapshots([crossed])
    assert result2["rejected"]==1
    assert result2["reasons"]["CROSSED_TICKER"]==1

    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM ticker_state").fetchone()[0]==0
        assert db.execute("SELECT COUNT(*) FROM market_events").fetchone()[0]==0
        assert db.execute("SELECT COUNT(*) FROM quality_issues").fetchone()[0]>=2