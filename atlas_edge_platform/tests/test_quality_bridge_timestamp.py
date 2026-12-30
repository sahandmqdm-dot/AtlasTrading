import json
from datetime import UTC

import pytest
from atlas_edge.domain import MarketEvent
from atlas_edge.quality_bridge import utc


def test_utc_accepts_z_timestamp():
    assert utc("2026-12-26T12:00:00Z") == "2026-12-26T12:00:00+00:00"


def test_utc_normalizes_offset_timestamp():
    assert utc("2026-12-26T15:30:00+03:30") == "2026-12-26T12:00:00+00:00"


@pytest.mark.parametrize("value", [None, "", "not-a-timestamp"])
def test_utc_rejects_missing_or_invalid_timestamp(value):
    with pytest.raises(ValueError, match="INVALID_TIMESTAMP"):
        utc(value)


@pytest.mark.parametrize("value", ["2026-12-26T12:00:00", "2026-12-26 12:00:00"])
def test_utc_rejects_timezone_naive_timestamp(value):
    with pytest.raises(ValueError, match="TIMEZONE_UNKNOWN"):
        utc(value)


def test_event_timestamps_enforce_order_and_utc():
    from datetime import datetime, timedelta

    from atlas_edge.quality_bridge import event_timestamps

    observed = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    current = observed + timedelta(milliseconds=5)
    available, received = event_timestamps(observed.isoformat(), current)
    assert available == received == current.isoformat()


def test_event_timestamps_reject_clock_regression():
    from datetime import datetime, timedelta

    from atlas_edge.quality_bridge import event_timestamps

    observed = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    with pytest.raises(ValueError, match="CLOCK_REGRESSION"):
        event_timestamps(observed.isoformat(), observed - timedelta(milliseconds=1))


def test_market_event_normalizes_offsets_and_records_timestamp_metadata():
    event = MarketEvent.create(
        venue="bitget",
        symbol="BTCUSDT",
        market_type="PERPETUAL",
        kind="TRADE",
        payload={"price": "100"},
        exchange_ts_ms=None,
        source="test",
        observed_at="2026-12-26T15:30:00+03:30",
        available_at="2026-12-26T15:30:00+03:30",
        received_at="2026-12-26T12:00:01Z",
    )
    payload = json.loads(event.payload_json)
    metadata = payload["_timestamp_metadata"]
    assert event.observed_at == "2026-12-26T12:00:00+00:00"
    assert event.available_at == "2026-12-26T12:00:00+00:00"
    assert event.received_at == "2026-12-26T12:00:01+00:00"
    assert payload["price"] == "100"
    assert metadata["timestamp_timezone"] == "UTC"
    assert metadata["timestamp_sources"]["observed_at"] == "PROVIDER_ISO8601"
    assert metadata["raw_timestamps"]["observed_at"].endswith("+03:30")
    assert metadata["host_timezone"]
    assert metadata["clock_sync_status"] in {"SYNCED_RECENTLY", "UNVERIFIED"}


def test_market_event_rejects_naive_timestamp_instead_of_assuming_utc():
    with pytest.raises(ValueError, match="TIMEZONE_UNKNOWN"):
        MarketEvent.create(
            venue="bitget",
            symbol="BTCUSDT",
            market_type="PERPETUAL",
            kind="TRADE",
            payload={"price": "100"},
            exchange_ts_ms=None,
            source="test",
            observed_at="2026-12-26T12:00:00",
        )


def test_market_event_records_exchange_epoch_as_timestamp_source():
    event = MarketEvent.create(
        venue="bitget",
        symbol="BTCUSDT",
        market_type="PERPETUAL",
        kind="TRADE",
        payload={"price": "100"},
        exchange_ts_ms=1798286400000,
        source="test",
    )
    metadata = json.loads(event.payload_json)["_timestamp_metadata"]
    assert event.observed_at.endswith("+00:00")
    assert metadata["timestamp_sources"]["observed_at"] == "EXCHANGE_EPOCH_MS"


def test_quality_bridge_event_persists_utc_and_metadata():
    import sqlite3

    from atlas_edge.quality_bridge import event as insert_event

    db = sqlite3.connect(":memory:")
    db.execute("""create table market_events(
        event_id text,venue text,symbol text,market_type text,kind text,
        exchange_ts_ms integer,received_at text,available_at text,observed_at text,
        source text,payload_json text,schema_version integer,sequence text,
        snapshot_id text,is_backfill integer,inserted_at text
    )""")
    insert_event(
        db,
        "evt-1",
        "nobitex",
        "BTCUSDT",
        "MARGIN",
        "SYMBOL_HEALTH",
        1798286400000,
        "2026-12-26T12:00:01Z",
        "2026-12-26T15:30:00+03:30",
        {"status": "OK"},
    )
    row = db.execute(
        "select received_at,available_at,observed_at,payload_json from market_events"
    ).fetchone()
    payload = json.loads(row[3])
    assert row[0] == row[1] == "2026-12-26T12:00:01+00:00"
    assert row[2] == "2026-12-26T12:00:00+00:00"
    assert payload["_timestamp_metadata"]["timestamp_timezone"] == "UTC"
    assert payload["_timestamp_metadata"]["raw_timestamps"]["observed_at"].endswith("+03:30")


def test_domain_clock_sync_status_reflects_clock_authority_sample(monkeypatch):
    from types import SimpleNamespace

    import atlas_edge.domain as domain

    monkeypatch.setattr(
        domain._CLOCK_AUTHORITY,
        "sample",
        lambda: SimpleNamespace(trusted=True),
    )
    assert domain.clock_sync_status() == "SYNCED_RECENTLY"

    monkeypatch.setattr(
        domain._CLOCK_AUTHORITY,
        "sample",
        lambda: SimpleNamespace(trusted=False),
    )
    assert domain.clock_sync_status() == "UNVERIFIED"
