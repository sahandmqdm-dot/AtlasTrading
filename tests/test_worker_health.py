import json
from datetime import UTC, datetime, timedelta

import pytest

from atlas.operations.worker_health import read_worker_health


def _write(path, **updates):
    payload = {"status": "cycle_complete", "at": "2026-12-03T20:00:00+00:00",
               "cycle": 4, "pid": 123, "resolved": 12, "pending_before": 50,
               "fetch_error_count": 0, "failed_provider_markets": 0,
               "execution_authorized": False}
    payload.update(updates)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_fresh_clean_heartbeat_is_running(tmp_path):
    path = tmp_path / "heartbeat.json"
    _write(path)
    result = read_worker_health(path, stale_after_seconds=600,
                                now=datetime(2026, 12, 3, 20, 1, tzinfo=UTC))
    assert result["status"] == "RUNNING"
    assert result["resolved"] == 12
    assert result["execution_authorized"] is False


def test_provider_failures_are_degraded_not_healthy(tmp_path):
    path = tmp_path / "heartbeat.json"
    _write(path, fetch_error_count=1)
    result = read_worker_health(path, stale_after_seconds=600,
                                now=datetime(2026, 12, 3, 20, 1, tzinfo=UTC))
    assert result["status"] == "DEGRADED"
    assert result["reason"] == "PROVIDER_FAILURES"


def test_stale_missing_and_future_heartbeats_fail_closed(tmp_path):
    path = tmp_path / "heartbeat.json"
    assert read_worker_health(path, stale_after_seconds=60)["status"] == "UNKNOWN"
    _write(path)
    stale = read_worker_health(path, stale_after_seconds=60,
                              now=datetime(2026, 12, 3, 20, 2, tzinfo=UTC))
    assert stale["status"] == "STALE"
    _write(path, at="2026-12-03T21:00:00+00:00")
    future = read_worker_health(path, stale_after_seconds=60,
                                now=datetime(2026, 12, 3, 20, 0, tzinfo=UTC))
    assert future["status"] == "INVALID"


def test_invalid_timestamp_and_naive_now_are_rejected_or_reported(tmp_path):
    path = tmp_path / "heartbeat.json"
    _write(path, at="not-a-time")
    assert read_worker_health(path, stale_after_seconds=60)["status"] == "INVALID"
    with pytest.raises(ValueError):
        read_worker_health(path, stale_after_seconds=60, now=datetime(2026, 12, 3))
