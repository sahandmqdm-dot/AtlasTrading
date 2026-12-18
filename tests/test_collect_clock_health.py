from __future__ import annotations

from datetime import UTC, datetime

import pytest

from atlas.market_data.clock_health_store import ClockHealthStore
from atlas.market_data.okx import OKXMarketDataError, OKXTransientMarketDataError
from scripts.collect_clock_health import collect


class FakeClockProvider:
    name = "okx"

    def __init__(self):
        self.calls = 0

    def clock_health(self):
        self.calls += 1
        now = datetime(2026, 12, 15, 0, 0, self.calls, tzinfo=UTC).isoformat()
        return {
            "provider": "okx",
            "status": "MEASURED",
            "provider_time": now,
            "local_midpoint": now,
            "offset_ms": "1.250",
            "round_trip_ms": "12.000",
            "uncertainty_ms": "6.000",
        }


def test_collector_persists_samples_and_is_idempotent(tmp_path):
    store = ClockHealthStore(tmp_path / "clock.sqlite3")
    provider = FakeClockProvider()
    try:
        inserted, duplicates = collect(provider, store, samples=3, interval_seconds=0)
        assert (inserted, duplicates) == (3, 0)
        assert provider.calls == 3
        assert store.verify() == (True, 3, None)
        assert len(store.recent(10)) == 3
    finally:
        store.close()


@pytest.mark.parametrize(
    ("samples", "interval"),
    [(0, 1), (True, 1), (1, -0.1), (1, float("nan")), (1, float("inf"))],
)
def test_collector_rejects_invalid_schedule(tmp_path, samples, interval):
    store = ClockHealthStore(tmp_path / "clock.sqlite3")
    try:
        with pytest.raises(ValueError):
            collect(FakeClockProvider(), store, samples=samples, interval_seconds=interval)
    finally:
        store.close()


def test_collector_retries_only_transient_errors_with_exponential_backoff(tmp_path):
    class FlakyProvider(FakeClockProvider):
        def clock_health(self):
            self.calls += 1
            if self.calls < 3:
                raise OKXTransientMarketDataError("temporary network timeout")
            return {
                "provider": "okx",
                "status": "MEASURED",
                "provider_time": "2026-12-15T00:00:03+00:00",
                "local_midpoint": "2026-12-15T00:00:03+00:00",
                "offset_ms": "1.250",
                "round_trip_ms": "12.000",
                "uncertainty_ms": "6.000",
            }

    store = ClockHealthStore(tmp_path / "clock.sqlite3")
    provider = FlakyProvider()
    delays = []
    retries = []
    try:
        inserted, duplicates = collect(
            provider,
            store,
            samples=1,
            interval_seconds=0,
            max_retries=2,
            retry_backoff_seconds=0.25,
            sleep_fn=delays.append,
            on_retry=lambda attempt, exc: retries.append((attempt, str(exc))),
        )
        assert (inserted, duplicates) == (1, 0)
        assert provider.calls == 3
        assert delays == [0.25, 0.5]
        assert [item[0] for item in retries] == [1, 2]
        assert store.verify() == (True, 1, None)
    finally:
        store.close()


def test_collector_does_not_retry_permanent_provider_errors(tmp_path):
    class InvalidProvider(FakeClockProvider):
        def clock_health(self):
            self.calls += 1
            raise OKXMarketDataError("invalid provider timestamp")

    store = ClockHealthStore(tmp_path / "clock.sqlite3")
    provider = InvalidProvider()
    try:
        with pytest.raises(OKXMarketDataError, match="invalid provider timestamp"):
            collect(
                provider,
                store,
                samples=1,
                interval_seconds=0,
                max_retries=3,
                sleep_fn=lambda _: pytest.fail("permanent errors must not be retried"),
            )
        assert provider.calls == 1
        assert store.verify() == (True, 0, None)
    finally:
        store.close()


@pytest.mark.parametrize("value", [-1, True, 1.5, 11])
def test_collector_rejects_invalid_retry_count(tmp_path, value):
    store = ClockHealthStore(tmp_path / "clock.sqlite3")
    try:
        with pytest.raises(ValueError, match="max_retries"):
            collect(
                FakeClockProvider(),
                store,
                samples=1,
                interval_seconds=0,
                max_retries=value,
            )
    finally:
        store.close()
