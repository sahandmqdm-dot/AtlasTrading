"""Local, one-shot CLI for research-only prediction outcome evaluation."""
from __future__ import annotations

import argparse
import json
import sys

from atlas.ai.prediction_journal import PredictionJournal


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="fetch public OHLCV and resolve pending research outcomes once")
    parser.add_argument("--limit", type=int, default=500, help="maximum pending observations (1..5000)")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 5000:
        parser.error("--limit must be in 1..5000")
    journal = PredictionJournal()
    pending = journal.pending(limit=args.limit)
    summary = {"mode": "inspect_only", "pending_count": len(pending), "markets": sorted({f"{x['symbol']}/{x['timeframe']}" for x in pending}), "database": str(journal.path)}
    if not args.run:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        print("No network requests made. Add --run to fetch public futures candles and resolve outcomes once.")
        return 0
    if not pending:
        print(json.dumps({**summary, "mode": "run_once", "resolved": 0, "note": "no pending predictions; no network calls"}, indent=2, ensure_ascii=False))
        return 0
    try:
        from atlas.ai.outcome_service import build_public_futures_providers, run_provider_outcome_cycle
        report = run_provider_outcome_cycle(journal, build_public_futures_providers(), limit=args.limit)
    except Exception as exc:
        print(json.dumps({"mode": "run_once", "status": "error", "error": f"{type(exc).__name__}: {exc}"}, indent=2), file=sys.stderr)
        return 2
    print(json.dumps({"mode": "run_once", **report}, indent=2, ensure_ascii=False, default=str))
    return 0 if not report.get("fetch_error_count") else 1


if __name__ == "__main__":
    raise SystemExit(main())
