#!/usr/bin/env python3
"""Report forward order-book coverage and spread-OOS readiness."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from atlas.research.execution_data_quality import build_execution_data_quality_report
from atlas.research.ohlcv_store import OHLCVDatasetStore


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT"])
    parser.add_argument("--interval-seconds", type=float, default=30.0)
    parser.add_argument("--min-hours", type=float, default=168.0)
    parser.add_argument("--min-density", type=float, default=0.80)
    parser.add_argument("--max-gap-seconds", type=float, default=600.0)
    parser.add_argument("--source", default="bitget_linear",
                        help="Exact order-book source ID; Futures default is bitget_linear")
    parser.add_argument("--since", default=None, help="UTC ISO timestamp; defaults to current collector run start when available")
    parser.add_argument("--output", default=str(ROOT / "runtime/state/execution_costs/quality_latest.json"))
    args = parser.parse_args()
    if args.interval_seconds <= 0 or args.min_hours < 0 or not 0 <= args.min_density <= 1 or args.max_gap_seconds <= 0:
        parser.error("invalid quality thresholds")
    db_path = Path(os.environ.get("ATLAS_RESEARCH_DB", str(ROOT / "runtime/state/research_ohlcv.sqlite3"))).expanduser()
    store = OHLCVDatasetStore(db_path)
    start = None
    if args.since:
        from datetime import datetime
        start = datetime.fromisoformat(args.since.replace("Z", "+00:00"))
        if start.tzinfo is None or start.utcoffset() is None:
            parser.error("--since must include a timezone (UTC recommended)")
    else:
        state_path = ROOT / "runtime/state/execution_costs/collector_state.json"
        if state_path.exists():
            state = json.loads(state_path.read_text(encoding="utf-8"))
            if state.get("started_at"):
                from datetime import datetime
                start = datetime.fromisoformat(state["started_at"])
    report = build_execution_data_quality_report(
        store, args.symbols, expected_interval_seconds=args.interval_seconds,
        min_hours=args.min_hours, min_density=args.min_density,
        max_gap_seconds=args.max_gap_seconds, start=start,
        expected_source=args.source,
    )
    output = Path(args.output).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    print(f"\nSaved: {output}")
    return 0 if report["status"] == "eligible" else 2


if __name__ == "__main__":
    raise SystemExit(main())
