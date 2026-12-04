#!/usr/bin/env python3
"""Read-only, provenance-preserving cross-venue Futures collector.

Captures independent mark, derivatives metrics, completed OHLCV and L2 families.
Raw observations are idempotently archived in SQLite; no provider data is blended.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas.market_data.bybit import BybitMarketDataProvider
from atlas.market_data.bitget import BitgetMarketDataProvider
from atlas.market_data.cross_venue import compare_linear_marks
from atlas.research.ohlcv_store import OHLCVDatasetStore
from atlas.operations.storage_health import storage_health

DEFAULT_SYMBOLS = (
    "BTCUSDT,ETHUSDT,LINKUSDT,HYPEUSDT,ZECUSDT,NEARUSDT,"
    "ENAUSDT,SUIUSDT,ARBUSDT,INJUSDT,PEPEUSDT"
)


def utc_now() -> datetime:
    return datetime.now(UTC)


def json_safe(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return value


def parse_ts(value: Any) -> datetime:
    ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise ValueError("exchange timestamp must be timezone-aware")
    return ts.astimezone(UTC)


def init_event_store(path: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path, timeout=20) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("""CREATE TABLE IF NOT EXISTS futures_market_observations (
            event_id TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            symbol TEXT NOT NULL,
            market_type TEXT NOT NULL,
            event_type TEXT NOT NULL,
            exchange_ts TEXT,
            receive_ts TEXT NOT NULL,
            processing_ts TEXT NOT NULL,
            quality_status TEXT NOT NULL,
            payload_json TEXT NOT NULL
        )""")
        db.execute("""CREATE INDEX IF NOT EXISTS idx_futures_obs_lookup
            ON futures_market_observations(symbol,provider,event_type,exchange_ts)""")
        db.execute("""CREATE INDEX IF NOT EXISTS idx_futures_obs_received
            ON futures_market_observations(receive_ts)""")


def persist_observation(db_path: str, *, provider: str, symbol: str,
                        event_type: str, exchange_ts: datetime | None,
                        receive_ts: datetime, payload: dict,
                        quality_status: str) -> bool:
    canonical = json.dumps(json_safe(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    identity = "|".join((provider, symbol, event_type,
                         exchange_ts.isoformat() if exchange_ts else "",
                         canonical))
    event_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    with sqlite3.connect(db_path, timeout=20) as db:
        cursor = db.execute(
            """INSERT OR IGNORE INTO futures_market_observations
            VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (event_id, provider, symbol, "linear_perpetual", event_type,
             exchange_ts.isoformat() if exchange_ts else None,
             receive_ts.isoformat(), utc_now().isoformat(), quality_status, canonical),
        )
        return cursor.rowcount == 1


def age_status(exchange_ts: datetime, receive_ts: datetime, max_age: float) -> tuple[float, str]:
    age = (receive_ts - exchange_ts).total_seconds()
    if age < -5:
        return round(age, 3), "FUTURE_TIMESTAMP"
    if age > max_age:
        return round(age, 3), "STALE"
    return round(age, 3), "FRESH"


def capture_family(provider, provider_name: str, symbol: str, family: str,
                   receive_ts: datetime, db_path: str, max_age: float,
                   capture: dict) -> dict:
    """One endpoint family is isolated: its failure never suppresses siblings."""
    started = time.monotonic()
    result: dict[str, Any] = {
        "provider": provider_name,
        "family": family,
        "receive_ts": receive_ts.isoformat(),
    }
    try:
        if family == "mark":
            payload = provider.fetch_mark_price(symbol)
            exchange_ts = parse_ts(payload["timestamp"])
        elif family == "metrics":
            payload = provider.fetch_current_derivatives_metrics(symbol)
            exchange_ts = parse_ts(payload["timestamp"])
        elif family == "ohlcv":
            candles = provider.fetch_ohlcv(symbol, "5m", limit=4)
            if not candles:
                raise ValueError("empty OHLCV response")
            now = utc_now()
            closed = [c for c in candles if c.timestamp.astimezone(UTC).timestamp() + 300 <= now.timestamp()]
            added = capture["ohlcv_store"].add_candles(closed) if closed else 0
            payload = {
                "timeframe": "5m",
                "fetched": len(candles),
                "completed": len(closed),
                "added": added,
                "candles": [{
                    "timestamp": c.timestamp.isoformat(),
                    "open": str(c.open), "high": str(c.high),
                    "low": str(c.low), "close": str(c.close),
                    "volume": str(c.volume),
                } for c in closed],
            }
            exchange_ts = closed[-1].timestamp.astimezone(UTC) if closed else None
        elif family == "order_book":
            payload = provider.fetch_order_book_snapshot(symbol, limit=capture["book_depth"])
            exchange_ts = parse_ts(payload["timestamp"])
        else:
            raise ValueError(f"unknown family: {family}")

        if family in ("mark", "metrics", "order_book"):
            age, status = age_status(exchange_ts, receive_ts, max_age)
        else:
            age, status = (None, "NO_COMPLETED_BAR") if exchange_ts is None else age_status(
                exchange_ts + timedelta(minutes=5), receive_ts, max_age
            )
        payload = json_safe(payload)
        persisted = persist_observation(
            db_path, provider=provider_name, symbol=symbol, event_type=family,
            exchange_ts=exchange_ts, receive_ts=receive_ts, payload=payload,
            quality_status=status,
        )
        result.update({
            "status": status,
            "exchange_ts": exchange_ts.isoformat() if exchange_ts else None,
            "age_seconds": age,
            "persisted_new_event": persisted,
            "payload": payload,
        })
    except Exception as exc:
        result.update({
            "status": "ERROR",
            "error": {"type": type(exc).__name__, "detail": str(exc)[:240]},
        })
    result["processing_ts"] = utc_now().isoformat()
    result["processing_ms"] = round((time.monotonic() - started) * 1000, 3)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", default=DEFAULT_SYMBOLS)
    parser.add_argument("--interval-seconds", type=int, default=60)
    parser.add_argument("--retention-days", type=int, default=30)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--output", default="runtime/state/futures_quality")
    parser.add_argument("--database", default=os.environ.get(
        "ATLAS_RESEARCH_DB", "runtime/state/research_90d_clean.sqlite3"))
    parser.add_argument("--book-depth", type=int, default=50)
    parser.add_argument("--max-mark-age-seconds", type=float, default=10)
    parser.add_argument("--max-metrics-age-seconds", type=float, default=30)
    parser.add_argument("--max-book-age-seconds", type=float, default=10)
    args = parser.parse_args()
    if (args.interval_seconds < 15 or not 1 <= args.retention_days <= 90
            or not 1 <= args.book_depth <= 150
            or min(args.max_mark_age_seconds, args.max_metrics_age_seconds,
                   args.max_book_age_seconds) <= 0):
        parser.error("interval >=15s, retention 1..90 days, depth 1..150 and positive age limits required")

    symbols = tuple(sorted({s.strip().upper() for s in args.symbols.split(",") if s.strip()}))
    if not symbols:
        parser.error("at least one symbol required")

    capacity = storage_health(ROOT)
    if not capacity["research_writes_allowed"]:
        print(json.dumps({"status": "paused", "reason": "STORAGE_CAPACITY_GUARD", "storage": capacity}), flush=True)
        return 4
    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)
    init_event_store(args.database)
    capture = {
        "ohlcv_store": OHLCVDatasetStore(args.database),
        "book_depth": args.book_depth,
    }
    providers = {
        "bybit": BybitMarketDataProvider(market_type="linear", timeout_seconds=7),
        "bitget": BitgetMarketDataProvider(timeout_seconds=7),
    }
    family_age = {
        "mark": args.max_mark_age_seconds,
        "metrics": args.max_metrics_age_seconds,
        "ohlcv": 900,
        "order_book": args.max_book_age_seconds,
    }

    while True:
        capacity = storage_health(ROOT)
        if not capacity["research_writes_allowed"]:
            print(json.dumps({"status": "paused", "reason": "STORAGE_CAPACITY_GUARD", "storage": capacity}), flush=True)
            break
        cycle_started = time.monotonic()
        cycle_ts = utc_now()
        records = []
        for symbol in symbols:
            row = {
                "captured_at": cycle_ts.isoformat(),
                "symbol": symbol,
                "contract_type": "linear_perpetual",
                "quote": "USDT",
                "sources": {},
                "quality": {},
            }
            for name, provider in providers.items():
                families = {}
                row["sources"][name] = families
                for family in ("mark", "metrics", "ohlcv", "order_book"):
                    receive_ts = utc_now()
                    families[family] = capture_family(
                        provider, name, symbol, family, receive_ts,
                        args.database, family_age[family], capture,
                    )
                mark = families["mark"]
                if mark["status"] == "FRESH":
                    row["quality"].setdefault("fresh_marks", []).append(name)

            bybit_mark = row["sources"]["bybit"]["mark"]
            bitget_mark = row["sources"]["bitget"]["mark"]
            if bybit_mark["status"] == "FRESH" and bitget_mark["status"] == "FRESH":
                try:
                    row["quality"]["cross_venue_mark"] = compare_linear_marks(
                        {"source": "bybit", "symbol": symbol, "market_type": "linear",
                         "quote": "USDT", **bybit_mark["payload"]},
                        {"source": "bitget", "symbol": symbol, "market_type": "linear",
                         "quote": "USDT", **bitget_mark["payload"]},
                    )
                except Exception as exc:
                    row["quality"]["cross_venue_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
            else:
                row["quality"]["cross_venue_mark"] = {
                    "status": "UNKNOWN",
                    "reason": "both venues must provide fresh mark prices",
                }
            records.append(row)

        target = output_dir / f"futures-quality-{cycle_ts:%Y-%m-%d}.jsonl"
        with target.open("a", encoding="utf-8") as handle:
            for row in records:
                handle.write(json.dumps(row, separators=(",", ":"), ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

        cutoff = cycle_ts - timedelta(days=args.retention_days)
        for file in output_dir.glob("futures-quality-*.jsonl"):
            try:
                if datetime.strptime(file.stem[-10:], "%Y-%m-%d").replace(tzinfo=UTC) < cutoff:
                    file.unlink()
            except ValueError:
                continue
        with sqlite3.connect(args.database, timeout=20) as db:
            db.execute("DELETE FROM futures_market_observations WHERE receive_ts < ?",
                       (cutoff.isoformat(),))

        family_counts = {}
        for family in ("mark", "metrics", "ohlcv", "order_book"):
            family_counts[family] = sum(
                1 for row in records for source in row["sources"].values()
                if source[family]["status"] in ("FRESH", "STALE", "NO_COMPLETED_BAR")
            )
        print(json.dumps({
            "captured_at": cycle_ts.isoformat(),
            "symbols": len(records),
            "provider_count": len(providers),
            "family_observations": family_counts,
            "cross_venue_comparable": sum(
                r["quality"].get("cross_venue_mark", {}).get("status") == "COMPARABLE_DIAGNOSTIC_ONLY"
                for r in records
            ),
            "jsonl": str(target),
            "database": str(args.database),
            "cycle_seconds": round(time.monotonic() - cycle_started, 3),
            "execution_authorized": False,
        }, ensure_ascii=False), flush=True)
        if args.once:
            return
        time.sleep(max(1, args.interval_seconds - (time.monotonic() - cycle_started)))


if __name__ == "__main__":
    raise SystemExit(main())
