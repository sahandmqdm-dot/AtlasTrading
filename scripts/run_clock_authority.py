"""Run one or more diagnostic Clock Authority cycles on Windows or other hosts."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def acquire_single_instance_lock(database: Path):
    """Prevent concurrent writers from interleaving observations in one journal."""
    lock_path = database.with_suffix(database.suffix + ".runner.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    if lock_path.stat().st_size == 0:
        handle.write(b"\\0")
        handle.flush()
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, BlockingIOError):
        handle.close()
        return None
    return handle

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas.market_data.clock_authority.journal import ClockAuthorityJournal  # noqa: E402
from atlas.market_data.clock_authority.probes import build_default_probes  # noqa: E402
from atlas.market_data.clock_authority.registry import ClockSourceRegistry  # noqa: E402
from atlas.market_data.clock_authority.supervisor import ClockAuthority  # noqa: E402
from atlas.market_data.time_health_gate import parse_w32tm_status  # noqa: E402


def windows_time_status():
    if os.name != "nt":
        return {"synchronized": False, "source": None, "stratum": 0,
                "last_successful_sync_at": None}
    try:
        result = subprocess.run(
            ["w32tm", "/query", "/status"], capture_output=True, text=True,
            timeout=5, check=False,
        )
        if result.returncode != 0:
            return {"synchronized": False, "source": None, "stratum": 0,
                    "last_successful_sync_at": None}
        return parse_w32tm_status(result.stdout)
    except (OSError, subprocess.TimeoutExpired):
        return {"synchronized": False, "source": None, "stratum": 0,
                "last_successful_sync_at": None}


def main():
    parser = argparse.ArgumentParser(description="Atlas Clock Authority diagnostic runner")
    parser.add_argument("--database", type=Path,
                        default=Path("runtime/clock_authority.sqlite3"))
    parser.add_argument("--cycles", type=int, default=1)
    parser.add_argument("--interval-seconds", type=float, default=30)
    parser.add_argument(
        "--quiet", action="store_true",
        help="Do not write cycle JSON to stdout; the SQLite journal remains authoritative",
    )
    parser.add_argument("--https-proxy", default=None,
                        help="Optional explicit HTTPS proxy, e.g. http://127.0.0.1:8580")
    args = parser.parse_args()
    if args.cycles < 1 or args.interval_seconds < 0:
        parser.error("cycles must be >= 1 and interval-seconds must be >= 0")
    lock_handle = acquire_single_instance_lock(args.database.resolve())
    if lock_handle is None:
        print(json.dumps({"status": "ALREADY_RUNNING", "database": str(args.database.resolve())}), flush=True)
        return 0
    registry = ClockSourceRegistry()
    journal = ClockAuthorityJournal(args.database)
    authority = ClockAuthority(
        registry, journal, build_default_probes(proxy_url=args.https_proxy)
    )
    try:
        for index in range(args.cycles):
            report = authority.run_cycle(windows_time_status())
            if not args.quiet:
                print(json.dumps(report, sort_keys=True), flush=True)
            if index + 1 < args.cycles:
                time.sleep(args.interval_seconds)
        ok, count, broken = journal.verify()
        if not args.quiet:
            print(json.dumps({"journal_integrity": ok, "records": count,
                              "broken_sequence": broken,
                              "pit_certified": False, "execution_authorized": False}))
        return 0 if ok else 2
    finally:
        journal.close()


if __name__ == "__main__":
    raise SystemExit(main())
