"""Collect read-only OKX clock diagnostics into Atlas' append-only journal.

This utility never reads credentials, submits orders, or changes execution gates.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path

# Support both `python scripts/collect_clock_health.py` and module execution.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from atlas.market_data.clock_health_store import ClockHealthSample, ClockHealthStore  # noqa: E402
from atlas.market_data.okx import (  # noqa: E402
    OKXMarketDataError,
    OKXMarketDataProvider,
    OKXTransientMarketDataError,
)


def collect(
    provider: OKXMarketDataProvider,
    store: ClockHealthStore,
    *,
    samples: int,
    interval_seconds: float,
    max_retries: int = 2,
    retry_backoff_seconds: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    on_sample: Callable[[int, bool], None] | None = None,
    on_retry: Callable[[int, Exception], None] | None = None,
) -> tuple[int, int]:
    if isinstance(samples, bool) or not isinstance(samples, int) or samples < 1:
        raise ValueError("samples must be an integer >= 1")
    if not isfinite(interval_seconds) or interval_seconds < 0:
        raise ValueError("interval_seconds must be finite and non-negative")
    if (
        isinstance(max_retries, bool)
        or not isinstance(max_retries, int)
        or not 0 <= max_retries <= 10
    ):
        raise ValueError("max_retries must be an integer between 0 and 10")
    if not isfinite(retry_backoff_seconds) or retry_backoff_seconds < 0:
        raise ValueError("retry_backoff_seconds must be finite and non-negative")
    inserted = duplicates = 0
    for index in range(samples):
        for attempt in range(max_retries + 1):
            try:
                measurement = provider.clock_health()
                evidence = ClockHealthSample(
                    **measurement,
                    recorded_at=datetime.now(UTC).isoformat(),
                )
                was_inserted = store.append(evidence)
                inserted += int(was_inserted)
                duplicates += int(not was_inserted)
                if on_sample:
                    on_sample(index + 1, was_inserted)
                break
            except OKXTransientMarketDataError as exc:
                if attempt >= max_retries:
                    raise
                delay = retry_backoff_seconds * (2**attempt)
                if on_retry:
                    on_retry(attempt + 1, exc)
                if delay:
                    sleep_fn(delay)
        if index + 1 < samples and interval_seconds:
            sleep_fn(interval_seconds)
    return inserted, duplicates


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect read-only OKX clock evidence")
    parser.add_argument("--samples", type=int, default=1, help="number of samples (default: 1)")
    parser.add_argument("--interval-seconds", type=float, default=30.0)
    parser.add_argument("--timeout-seconds", type=float, default=8.0)
    parser.add_argument("--max-retries", type=int, default=2)
    parser.add_argument("--retry-backoff-seconds", type=float, default=1.0)
    parser.add_argument("--database", type=Path, default=Path("runtime/clock_health.sqlite3"))
    args = parser.parse_args()
    if (
        args.samples < 1
        or args.interval_seconds < 0
        or not isfinite(args.interval_seconds)
        or not isfinite(args.timeout_seconds)
        or args.timeout_seconds <= 0
        or args.max_retries < 0
        or args.max_retries > 10
        or not isfinite(args.retry_backoff_seconds)
        or args.retry_backoff_seconds < 0
    ):
        parser.error(
            "samples >= 1, interval >= 0, timeout > 0, retries in [0, 10] and backoff >= 0 required"
        )

    store = ClockHealthStore(args.database)
    try:
        inserted, duplicates = collect(
            OKXMarketDataProvider(timeout_seconds=args.timeout_seconds),
            store,
            samples=args.samples,
            interval_seconds=args.interval_seconds,
            max_retries=args.max_retries,
            retry_backoff_seconds=args.retry_backoff_seconds,
            on_sample=lambda number, added: print(
                f"sample={number}/{args.samples} persisted={'yes' if added else 'duplicate'}"
            ),
            on_retry=lambda attempt, exc: print(
                f"retry={attempt}/{args.max_retries} reason={type(exc).__name__}: {exc}"
            ),
        )
        valid, checked, broken = store.verify()
        if not valid:
            print(f"ERROR: journal integrity failed at sequence {broken}")
            return 2
        print(
            f"complete inserted={inserted} duplicates={duplicates} "
            f"journal_records={checked} integrity=VALID"
        )
        return 0
    except (OKXMarketDataError, ValueError, OSError) as exc:
        print(f"ERROR: clock collection failed: {exc}")
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
