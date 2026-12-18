from __future__ import annotations

import io
import json

import pytest

from atlas.market_data import https_time_monitor as monitor
from atlas.market_data.clock_health_store import ClockHealthStore


class _Response(io.BytesIO):
    pass


def _payload(**changes):
    value = {
        "timeZone": "UTC",
        "dateTime": "2026-12-16T22:00:00.123456",
        "year": 2026,
        "month": 12,
        "day": 16,
        "hour": 22,
        "minute": 0,
        "seconds": 0,
        "milliSeconds": 123,
    }
    value.update(changes)
    return json.dumps(value).encode("utf-8")


def test_https_clock_sample_is_diagnostic_and_storeable(monkeypatch, tmp_path):
    monkeypatch.setattr(monitor, "urlopen", lambda *_args, **_kwargs: _Response(_payload()))
    sample = monitor.collect_https_clock_sample()
    assert sample.provider == "timeapi_io"
    assert sample.status in {"MEASURED", "HIGH_RTT"}
    assert float(sample.uncertainty_ms) >= float(sample.round_trip_ms) / 2

    store = ClockHealthStore(tmp_path / "clock.sqlite3")
    assert store.append(sample) is True
    assert store.verify() == (True, 1, None)
    assert store.recent()[0]["provider"] == "timeapi_io"
    store.close()


def test_https_clock_rejects_non_utc_provider_payload(monkeypatch):
    monkeypatch.setattr(
        monitor,
        "urlopen",
        lambda *_args, **_kwargs: _Response(_payload(timeZone="America/Los_Angeles")),
    )
    with pytest.raises(ValueError, match="UTC timezone"):
        monitor.collect_https_clock_sample()


def test_https_clock_requires_tls(monkeypatch):
    with pytest.raises(ValueError, match="HTTPS"):
        monitor.collect_https_clock_sample(endpoint="http://example.invalid/time")


def test_https_summary_never_certifies_pit(monkeypatch):
    monkeypatch.setattr(monitor, "urlopen", lambda *_args, **_kwargs: _Response(_payload()))
    sample = monitor.collect_https_clock_sample()
    result = monitor.summarize_https_clock_samples([sample])
    assert result["status"] == "DIAGNOSTIC_ONLY"
    assert result["pit_certified"] is False
    assert result["pit_gate_passed"] is False
    assert result["execution_authorized"] is False


def test_empty_https_summary_fails_closed():
    result = monitor.summarize_https_clock_samples([])
    assert result["status"] == "UNKNOWN"
    assert result["pit_certified"] is False
    assert result["execution_authorized"] is False
