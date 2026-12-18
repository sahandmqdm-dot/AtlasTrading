"""Collect independent HTTPS UTC diagnostics into Atlas' append-only clock journal.

This collector is diagnostic only: it never adjusts the host clock or opens PIT gates.
"""

from __future__ import annotations

import argparse
import sys
import time
from math import isfinite
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from atlas.market_data.clock_health_store import ClockHealthStore  # noqa: E402
from atlas.market_data.https_time_monitor import collect_https_clock_sample  # noqa: E402


def collect(
    store: ClockHealthStore,
    *,
    samples: int,
    interval_seconds: float,
    timeout_seconds: float,
    max_round_trip_ms: float,
    sleep_fn=time.sleep,
) -> tuple[int, int]:
    if isinstance(samples, bool) or not isinstance(samples, int) or samples < 1:
        raise ValueError("samples must be an integer >= 1")
    if not isfinite(interval_seconds) or interval_seconds < 0:
        raise ValueError("interval_seconds must be finite and non-negative")
    if not isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be finite and positive")
    if not isfinite(max_round_trip_ms) or max_round_trip_ms <= 0:
        raise ValueError("max_round_trip_ms must be finite and positive")

    inserted = duplicates = 0
    for index in range(samples):
        sample = collect_https_clock_sample(
            timeout_seconds=timeout_seconds,
            max_round_trip_ms=max_round_trip_ms,
        )
        was_inserted = store.append(sample)
        inserted += int(was_inserted)
        duplicates += int(not was_inserted)
        print(
            f"sample={index + 1}/{samples} status={sample.status} "
            f"offset_ms={sample.offset_ms} uncertainty_ms={sample.uncertainty_ms} "
            f"persisted={'yes' if was_inserted else 'duplicate'}"
        )
        if index + 1 < samples and interval_seconds:
            sleep_fn(interval_seconds)
    return inserted, duplicates


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect diagnostic HTTPS UTC clock evidence")
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--interval-seconds", type=float, default=10.0)
    parser.add_argument("--timeout-seconds", type=float, default=5.0)
    parser.add_argument("--max-round-trip-ms", type=float, default=1000.0)
    parser.add_argument("--database", type=Path, default=Path("runtime/clock_health.sqlite3"))
    args = parser.parse_args()
    if (
        args.samples < 1
        or not isfinite(args.interval_seconds)
        or args.interval_seconds < 0
        or not isfinite(args.timeout_seconds)
        or args.timeout_seconds <= 0
        or not isfinite(args.max_round_trip_ms)
        or args.max_round_trip_ms <= 0
    ):
        parser.error("samples >= 1, interval >= 0, timeout > 0, max RTT > 0 required")

    store = ClockHealthStore(args.database)
    try:
        inserted, duplicates = collect(
            store,
            samples=args.samples,
            interval_seconds=args.interval_seconds,
            timeout_seconds=args.timeout_seconds,
            max_round_trip_ms=args.max_round_trip_ms,
        )
        valid, checked, broken = store.verify()
        if not valid:
            print(f"ERROR: journal integrity failed at sequence {broken}")
            return 2
        print(
            f"complete inserted={inserted} duplicates={duplicates} "
            f"journal_records={checked} integrity=VALID "
            "pit_certified=false execution_authorized=false"
        )
        return 0
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"ERROR: HTTPS clock collection failed: {type(exc).__name__}: {exc}")
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
