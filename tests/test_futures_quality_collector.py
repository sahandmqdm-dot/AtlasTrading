from datetime import UTC, datetime, timedelta

from scripts.android.futures_quality_collector import (
    age_status,
    init_event_store,
    persist_observation,
)


def test_observation_archive_is_idempotent_and_preserves_provenance(tmp_path):
    db_path = str(tmp_path / "market.sqlite3")
    init_event_store(db_path)
    received = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    exchange = received - timedelta(seconds=1)
    payload = {"mark_price": "100.25", "source": "bitget"}

    assert persist_observation(
        db_path, provider="bitget", symbol="BTCUSDT", event_type="mark",
        exchange_ts=exchange, receive_ts=received, payload=payload,
        quality_status="FRESH",
    )
    assert not persist_observation(
        db_path, provider="bitget", symbol="BTCUSDT", event_type="mark",
        exchange_ts=exchange, receive_ts=received + timedelta(seconds=1),
        payload=payload, quality_status="FRESH",
    )

    import sqlite3
    with sqlite3.connect(db_path) as db:
        rows = db.execute(
            "SELECT provider,symbol,event_type,exchange_ts,receive_ts,quality_status "
            "FROM futures_market_observations"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0][:3] == ("bitget", "BTCUSDT", "mark")
    assert rows[0][3] == exchange.isoformat()
    assert rows[0][5] == "FRESH"


def test_age_status_rejects_future_and_stale_observations():
    received = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    assert age_status(received + timedelta(seconds=10), received, 5)[1] == "FUTURE_TIMESTAMP"
    assert age_status(received - timedelta(seconds=20), received, 5)[1] == "STALE"
    assert age_status(received - timedelta(seconds=1), received, 5)[1] == "FRESH"
