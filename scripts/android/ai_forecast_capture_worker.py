#!/usr/bin/env python3
"""Scheduled, read-only capture of audited futures forecasts into the AI journal."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import signal
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas.ai.journal_bridge import record_market_scan
from atlas.ai.prediction_journal import PredictionJournal
from atlas.analysis.engine import analyze_candles
from atlas.market_data.bitget import BitgetMarketDataProvider
from atlas.market_data.bybit import BybitMarketDataProvider
from atlas.market_data.okx import OKXMarketDataProvider
from atlas.market_data.router import FuturesOHLCVRouter
from atlas.market_data.quality import evaluate_futures_data_quality

DEFAULT_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT")
TIMEFRAME_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
STOP = False


def _signal_stop(_signum, _frame):
    global STOP
    STOP = True


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def parse_symbols(raw: str) -> tuple[str, ...]:
    symbols = tuple(dict.fromkeys(x.strip().upper() for x in raw.split(",") if x.strip()))
    if not symbols or any(not re.fullmatch(r"[A-Z0-9]{2,25}USDT", x) for x in symbols):
        raise ValueError("symbols must be comma-separated USDT perpetual tickers")
    if len(symbols) > 30:
        raise ValueError("at most 30 symbols are allowed per worker")
    return symbols


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    parser.add_argument("--timeframe", choices=tuple(TIMEFRAME_SECONDS), default="15m")
    parser.add_argument("--interval-seconds", type=int, default=900)
    parser.add_argument("--timeout-seconds", type=float, default=8.0)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    try:
        symbols = parse_symbols(args.symbols)
    except ValueError as exc:
        parser.error(str(exc))
    if not 300 <= args.interval_seconds <= 3600:
        parser.error("--interval-seconds must be in 300..3600")
    if not 0 < args.timeout_seconds <= 20:
        parser.error("--timeout-seconds must be in (0,20]")

    state_dir = ROOT / "runtime/state/ai_predictions"
    log_dir = ROOT / "runtime/logs"
    state_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    lock = open(state_dir / "capture-worker.lock", "a+", encoding="utf-8")
    try:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({"status": "already_running", "at": _utc_now()}))
        return 3

    heartbeat = state_dir / "capture-worker-state.json"
    log_path = log_dir / "ai-forecast-capture-worker.jsonl"

    def emit(event: dict) -> None:
        event.setdefault("at", _utc_now())
        encoded = json.dumps(event, ensure_ascii=False, sort_keys=True, default=str)
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(encoded + "\n")
        temporary = heartbeat.with_suffix(".tmp")
        temporary.write_text(json.dumps({**event, "pid": os.getpid()}, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        os.replace(temporary, heartbeat)
        print(encoded, flush=True)

    signal.signal(signal.SIGTERM, _signal_stop)
    signal.signal(signal.SIGINT, _signal_stop)
    providers = [
        BitgetMarketDataProvider(timeout_seconds=args.timeout_seconds),
        OKXMarketDataProvider(timeout_seconds=args.timeout_seconds),
        BybitMarketDataProvider(market_type="linear", timeout_seconds=min(args.timeout_seconds, 5.0)),
    ]
    journal = PredictionJournal()
    cycle = 0
    emit({"status": "started", "pid": os.getpid(), "symbols": symbols,
          "timeframe": args.timeframe, "interval_seconds": args.interval_seconds,
          "providers": [p.name for p in providers], "execution_authorized": False,
          "database": str(journal.path)})
    try:
        while not STOP:
            cycle += 1
            started = time.monotonic()
            results = []
            for symbol in symbols:
                if STOP:
                    break
                # Capture each exchange independently. The failover router is
                # intentionally instantiated with one provider so forecasts
                # retain their true source venue and never silently inherit a
                # different venue's candles.
                for provider in providers:
                    if STOP:
                        break
                    try:
                        routed = FuturesOHLCVRouter([provider], max_age_seconds=120).fetch_futures_ohlcv(
                            symbol, args.timeframe, 121
                        )
                        verified = {"bitget": "bitget:usdt_futures", "okx": "okx:swap", "bybit": "bybit:linear"}.get(routed.provider)
                        if verified is None:
                            raise ValueError("provider has no verified linear-futures descriptor")
                        interval_seconds = TIMEFRAME_SECONDS[args.timeframe]
                        quality = evaluate_futures_data_quality(
                            {
                                "provider": routed.provider,
                                "symbol": symbol,
                                "contract_id": f"{routed.provider}:{symbol}:linear:USDT",
                                "market_type": "linear_perpetual",
                                "quote": "USDT",
                                "observed_at": (
                                    routed.last_candle_at + __import__("datetime").timedelta(seconds=interval_seconds)
                                ).isoformat(),
                                "candles": [
                                    {
                                        "timestamp": candle.timestamp.isoformat(),
                                        "open": str(candle.open), "high": str(candle.high),
                                        "low": str(candle.low), "close": str(candle.close),
                                        "volume": str(candle.volume),
                                    }
                                    for candle in routed.candles
                                ],
                                "expected_candle_count": 120,
                            },
                            now=routed.checked_at,
                            # A completed 15m candle may naturally be nearly
                            # 15m old at the next candle boundary. Keep the
                            # hard stale cutoff at 1.5 intervals, but do not
                            # let the linear diagnostic score block every
                            # otherwise valid intrainterval research capture.
                            max_mark_age_seconds=max(120, int(interval_seconds * 1.5)),
                            min_score=75.0,
                            required_dimensions=("freshness", "completeness", "contract_integrity"),
                        )
                        if quality.gate != "ALLOW_RESEARCH":
                            results.append({
                                "symbol": symbol, "provider": routed.provider, "status": "blocked",
                                "reason": "futures_data_quality_gate", "quality": quality.to_dict(),
                            })
                            continue
                        scan = analyze_candles(
                            list(routed.candles),
                            verified_futures_provider=verified,
                            max_age_seconds=max(120, int(interval_seconds * 1.5)),
                        )
                        if not scan.data_quality.allowed or scan.audit is None:
                            results.append({"symbol": symbol, "provider": routed.provider,
                                            "status": "blocked", "reason": "data_quality_or_audit_gate"})
                            continue
                        ids = record_market_scan(journal, scan)
                        results.append({"symbol": symbol, "provider": routed.provider,
                                        "status": "captured_or_deduplicated",
                                        "source_candle": scan.latest_timestamp.isoformat(),
                                        "observation_ids": len(ids), "data_quality": scan.data_quality.decision,
                                        "futures_quality": quality.to_dict()})
                    except Exception as exc:
                        results.append({"symbol": symbol, "provider": provider.name, "status": "error",
                                        "error": f"{type(exc).__name__}: {str(exc)[:180]}"})
            ok = sum(x["status"] == "captured_or_deduplicated" for x in results)
            blocked = sum(x["status"] == "blocked" for x in results)
            errors = sum(x["status"] == "error" for x in results)
            emit({"status": "cycle_complete", "cycle": cycle, "duration_seconds": round(time.monotonic()-started, 3),
                  "symbols": len(symbols), "provider_market_attempts": len(results),
                  "captured_provider_markets": ok, "blocked_provider_markets": blocked,
                  "failed_provider_markets": errors, "results": results, "execution_authorized": False})
            if args.once or STOP:
                break
            remaining = max(0.0, args.interval_seconds - (time.monotonic() - started))
            deadline = time.monotonic() + remaining
            while not STOP and time.monotonic() < deadline:
                time.sleep(min(1.0, deadline - time.monotonic()))
    finally:
        emit({"status": "stopped", "cycle": cycle, "pid": os.getpid(), "execution_authorized": False})
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
