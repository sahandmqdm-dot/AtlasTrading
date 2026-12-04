"""Audit old Atlas signals against fully closed historical OHLCV; dry-run by default."""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas.trading.signal_history_validation import evaluate_open_signal_history


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--horizon', type=int, default=48, help='number of contiguous fully closed candles (default: 48)')
    parser.add_argument('--apply', action='store_true', help='persist outcomes to signals.sqlite3; default is read-only dry-run')
    parser.add_argument('--signals-db', default=None)
    parser.add_argument('--candles-db', default=None)
    args = parser.parse_args()
    kwargs = {'horizon': args.horizon, 'apply': args.apply}
    if args.signals_db: kwargs['signals_db'] = args.signals_db
    if args.candles_db: kwargs['candles_db'] = args.candles_db
    report = evaluate_open_signal_history(**kwargs)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if not report['skipped'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
