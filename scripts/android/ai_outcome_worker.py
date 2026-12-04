#!/usr/bin/env python3
"""Single-instance read-only worker that resolves matured Atlas AI forecasts."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import signal
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas.ai.outcome_service import build_public_futures_providers, run_provider_outcome_cycle
from atlas.ai.prediction_journal import PredictionJournal

STOP = False


def _stop(_signum, _frame):
    global STOP
    STOP = True


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true', help='run one evaluation cycle and exit')
    parser.add_argument('--interval-seconds', type=int, default=300)
    parser.add_argument('--limit', type=int, default=500)
    parser.add_argument('--timeout-seconds', type=float, default=6.0)
    args = parser.parse_args()
    if args.interval_seconds < 30 or args.interval_seconds > 3600:
        parser.error('--interval-seconds must be in 30..3600')
    if args.limit < 1 or args.limit > 5000:
        parser.error('--limit must be in 1..5000')
    if not 0 < args.timeout_seconds <= 20:
        parser.error('--timeout-seconds must be in (0,20]')

    state_dir = ROOT / 'runtime/state/ai_predictions'
    log_dir = ROOT / 'runtime/logs'
    state_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    lock_file = open(state_dir / 'outcome-worker.lock', 'a+', encoding='utf-8')
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({'status': 'already_running', 'at': _utc_now()}))
        return 3

    heartbeat = state_dir / 'outcome-worker-state.json'
    log_path = log_dir / 'ai-outcome-worker.jsonl'
    def emit(event: dict) -> None:
        event.setdefault('at', _utc_now())
        encoded = json.dumps(event, ensure_ascii=False, sort_keys=True, default=str)
        with open(log_path, 'a', encoding='utf-8') as handle:
            handle.write(encoded + '\n')
        temporary = heartbeat.with_suffix('.tmp')
        temporary.write_text(json.dumps({**event, 'pid': os.getpid()}, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
        os.replace(temporary, heartbeat)
        print(encoded, flush=True)

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    journal = PredictionJournal()
    providers = build_public_futures_providers(timeout_seconds=args.timeout_seconds)
    cycle = 0
    emit({'status': 'started', 'pid': os.getpid(), 'interval_seconds': args.interval_seconds,
          'limit': args.limit, 'database': str(journal.path),
          'providers': [provider.name for provider in providers],
          'execution_authorized': False})
    try:
        while not STOP:
            cycle += 1
            started = time.monotonic()
            pending = journal.pending(limit=args.limit)
            if not pending:
                report = {'mode': 'idle', 'examined': 0, 'resolved': 0,
                          'waiting_for_data': 0, 'waiting_for_horizon': 0,
                          'fetch_error_count': 0, 'error_count': 0}
            else:
                try:
                    report = run_provider_outcome_cycle(journal, providers, limit=args.limit)
                except Exception as exc:
                    report = {'mode': 'error', 'error': f'{type(exc).__name__}: {str(exc)[:240]}',
                              'fetch_error_count': 1}
            emit({'status': 'cycle_complete', 'cycle': cycle,
                  'duration_seconds': round(time.monotonic() - started, 3),
                  'pending_before': len(pending), **report,
                  'execution_authorized': False})
            if args.once or STOP:
                break
            remaining = max(0.0, args.interval_seconds - (time.monotonic() - started))
            deadline = time.monotonic() + remaining
            while not STOP and time.monotonic() < deadline:
                time.sleep(min(1.0, deadline - time.monotonic()))
    finally:
        emit({'status': 'stopped', 'cycle': cycle, 'pid': os.getpid()})
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        lock_file.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
