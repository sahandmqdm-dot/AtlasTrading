import pytest

from atlas.backtesting.replay_events import ReplayEvent, ReplayEventStore


def _event(event_id="evt-1", **changes):
    values = dict(
        event_id=event_id,
        agent_id="momentum",
        symbol="BTCUSDT",
        timeframe="15m",
        timestamp="2026-11-30T12:00:00Z",
        regime="TREND_UP",
        direction="LONG",
        gross_return_bps=20.0,
        cost_bps=3.0,
        net_return_bps=17.0,
        confidence=0.8,
        strategy_version="v1",
        data_snapshot_id="snapshot-1",
    )
    values.update(changes)
    return ReplayEvent(**values)


def test_append_and_duplicate_are_idempotent(tmp_path):
    store = ReplayEventStore(tmp_path / "events.sqlite")
    assert store.append(_event()) is True
    assert store.append(_event()) is False
    assert store.count() == 1
    assert store.verify() == (True, 1, None)
    store.close()


def test_duplicate_id_with_different_payload_is_rejected(tmp_path):
    store = ReplayEventStore(tmp_path / "events.sqlite")
    store.append(_event())
    with pytest.raises(ValueError, match="different payload"):
        store.append(_event(net_return_bps=99.0))
    assert store.count() == 1
    store.close()


def test_event_normalizes_symbol_and_timestamp_to_utc(tmp_path):
    store = ReplayEventStore(tmp_path / "events.sqlite")
    store.append(_event(symbol=" btcusdt ", timestamp="2026-11-30T15:30:00+03:30"))
    row = store.list_events()[0]
    assert row["symbol"] == "BTCUSDT"
    assert row["timestamp"] == "2026-11-30T12:00:00+00:00"
    store.close()


@pytest.mark.parametrize("timestamp", ["bad", "2026-11-30T12:00:00", ""])
def test_invalid_or_naive_timestamp_rejected(timestamp, tmp_path):
    store = ReplayEventStore(tmp_path / "events.sqlite")
    with pytest.raises(ValueError):
        store.append(_event(timestamp=timestamp))
    assert store.count() == 0
    store.close()


@pytest.mark.parametrize("direction", ["BUY", "DOWN", ""])
def test_invalid_direction_rejected(direction, tmp_path):
    store = ReplayEventStore(tmp_path / "events.sqlite")
    with pytest.raises(ValueError, match="direction"):
        store.append(_event(direction=direction))
    store.close()


def test_non_finite_numbers_and_negative_cost_rejected(tmp_path):
    store = ReplayEventStore(tmp_path / "events.sqlite")
    with pytest.raises(ValueError, match="finite"):
        store.append(_event(net_return_bps=float("nan")))
    with pytest.raises(ValueError, match="negative"):
        store.append(_event(cost_bps=-1))
    assert store.count() == 0
    store.close()


def test_filtering_is_separated_and_sorted_newest_first(tmp_path):
    store = ReplayEventStore(tmp_path / "events.sqlite")
    store.append(_event("evt-1"))
    store.append(_event("evt-2", agent_id="mean_reversion", symbol="ETHUSDT"))
    assert [r["event_id"] for r in store.list_events(agent_id="momentum")] == ["evt-1"]
    assert [r["event_id"] for r in store.list_events(symbol="ETHUSDT")] == ["evt-2"]
    assert [r["event_id"] for r in store.list_events()] == ["evt-2", "evt-1"]
    store.close()


def test_append_only_trigger_and_hash_chain_detect_tampering(tmp_path):
    store = ReplayEventStore(tmp_path / "events.sqlite")
    store.append(_event())
    store.append(_event("evt-2"))
    assert store.verify() == (True, 2, None)
    with pytest.raises(Exception, match="append-only"):
        store._db.execute("UPDATE replay_events SET payload_json='{}' WHERE event_id='evt-1'")
    store._db.execute("DROP TRIGGER replay_events_no_update")
    store._db.execute("UPDATE replay_events SET payload_json='{}' WHERE event_id='evt-1'")
    assert store.verify() == (False, 2, 1)
    store.close()
