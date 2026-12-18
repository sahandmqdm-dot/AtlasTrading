from __future__ import annotations

import sqlite3

import pytest

from atlas.market_data.clock_health_store import ClockHealthSample, ClockHealthStore


def _sample(**changes):
    values = {
        "provider": "okx",
        "status": "MEASURED",
        "provider_time": "2026-12-15T10:00:00+00:00",
        "local_midpoint": "2026-12-15T10:00:00+00:00",
        "offset_ms": "3.250",
        "round_trip_ms": "40.000",
        "uncertainty_ms": "20.000",
        "recorded_at": "2026-12-15T10:00:01+00:00",
    }
    values.update(changes)
    return ClockHealthSample(**values)


def test_append_verify_and_read_clock_evidence(tmp_path):
    store = ClockHealthStore(tmp_path / "clock.sqlite3")
    assert store.append(_sample()) is True
    assert store.append(_sample()) is False
    assert store.verify() == (True, 1, None)
    assert store.recent()[0]["provider"] == "okx"
    store.close()


@pytest.mark.parametrize(
    "changes",
    [
        {"provider": "unknown"},
        {"status": "ONLINE"},
        {"provider_time": "not-a-date"},
        {"local_midpoint": "2026-12-15T10:00:00"},
        {"offset_ms": "nan"},
        {"round_trip_ms": "-1"},
        {"uncertainty_ms": "1"},
    ],
)
def test_invalid_clock_evidence_is_rejected(tmp_path, changes):
    store = ClockHealthStore(tmp_path / "clock.sqlite3")
    with pytest.raises(ValueError):
        store.append(_sample(**changes))
    assert store.verify() == (True, 0, None)
    store.close()


def test_clock_journal_is_append_only_and_detects_tampering(tmp_path):
    store = ClockHealthStore(tmp_path / "clock.sqlite3")
    store.append(_sample())
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store._db.execute("UPDATE clock_health_samples SET payload_json='{}'")
    store._db.execute("DROP TRIGGER clock_health_no_update")
    store._db.execute("UPDATE clock_health_samples SET payload_json='{}'")
    store._db.commit()
    assert store.verify() == (False, 1, 1)
    with pytest.raises(ValueError, match="integrity failure"):
        store.append(_sample(recorded_at="2026-12-15T10:00:02+00:00"))
    store.close()
