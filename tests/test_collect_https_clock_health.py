from __future__ import annotations

from atlas.market_data.clock_health_store import ClockHealthStore
from atlas.market_data.https_time_monitor import ClockHealthSample
from scripts.collect_https_clock_health import collect


def _sample(index: int) -> ClockHealthSample:
    stamp = f"2026-12-16T22:00:0{index}+00:00"
    return ClockHealthSample(
        provider="timeapi_io",
        status="MEASURED",
        provider_time=stamp,
        local_midpoint=stamp,
        offset_ms="1500.000",
        round_trip_ms="400.000",
        uncertainty_ms="250.000",
        recorded_at=stamp,
    )


def test_https_collector_persists_hash_chained_samples(monkeypatch, tmp_path):
    calls = []

    def fake_collect(**_kwargs):
        sample = _sample(len(calls) + 1)
        calls.append(sample)
        return sample

    monkeypatch.setattr(
        "scripts.collect_https_clock_health.collect_https_clock_sample", fake_collect
    )
    store = ClockHealthStore(tmp_path / "clock.sqlite3")
    delays = []
    inserted, duplicates = collect(
        store,
        samples=3,
        interval_seconds=2,
        timeout_seconds=3,
        max_round_trip_ms=900,
        sleep_fn=delays.append,
    )
    assert (inserted, duplicates) == (3, 0)
    assert len(calls) == 3
    assert delays == [2, 2]
    assert store.verify() == (True, 3, None)
    assert all(row["provider"] == "timeapi_io" for row in store.recent())
    store.close()


def test_https_collector_validates_schedule(tmp_path):
    store = ClockHealthStore(tmp_path / "clock.sqlite3")
    try:
        try:
            collect(
                store,
                samples=0,
                interval_seconds=0,
                timeout_seconds=2,
                max_round_trip_ms=900,
            )
        except ValueError as exc:
            assert "samples" in str(exc)
        else:
            raise AssertionError("invalid sample count was accepted")
    finally:
        store.close()
