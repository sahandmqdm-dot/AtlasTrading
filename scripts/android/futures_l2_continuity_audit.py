#!/usr/bin/env python3
"""Audit timestamp continuity and depth coverage of authorized Bitget Futures L2 snapshots.

REST snapshots are atomic observations, not sequence-continuous websocket deltas.
This report measures temporal sampling quality only; it does not certify queue position
or exchange-native matching-engine continuity.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
from datetime import datetime, timezone
from pathlib import Path


def _dt(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"timestamp is timezone-naive: {value}")
    return parsed.astimezone(timezone.utc)


def build_report(database: str, symbols: list[str], expected_interval: float = 10.0,
                 max_gap: float = 30.0, min_depth: int = 50,
                 min_span_hours: float = 1.0) -> dict:
    db = sqlite3.connect(database)
    db.row_factory = sqlite3.Row
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "database": str(database),
        "source": "bitget_linear",
        "market_scope": "FUTURES_LINEAR_USDT_PERPETUAL",
        "snapshot_mode": "ATOMIC_REST_FULL_SNAPSHOT",
        "sequence_continuity": "NOT_PROVIDED_BY_REST_SNAPSHOTS",
        "thresholds": {"expected_interval_seconds": expected_interval,
                       "max_gap_seconds": max_gap, "min_depth_per_side": min_depth,
                       "min_observation_hours": min_span_hours},
        "symbols": {},
    }
    for symbol in symbols:
        rows = db.execute("""
            SELECT m.exchange_ts, m.receive_ts, m.exchange_age_seconds,
                   m.execution_authorized, m.market_scope, m.snapshot_mode,
                   COALESCE(SUM(CASE WHEN l.side='bid' THEN 1 ELSE 0 END),0) bid_levels,
                   COALESCE(SUM(CASE WHEN l.side='ask' THEN 1 ELSE 0 END),0) ask_levels
            FROM futures_l2_snapshot_metadata m
            LEFT JOIN order_book_levels l
              ON l.symbol=m.symbol AND l.timestamp=m.exchange_ts AND l.source=m.source
            WHERE m.symbol=? AND m.source='bitget_linear'
            GROUP BY m.symbol,m.exchange_ts,m.receive_ts,m.exchange_age_seconds,
                     m.execution_authorized,m.market_scope,m.snapshot_mode
            ORDER BY m.exchange_ts
        """, (symbol.upper(),)).fetchall()
        authorized = [r for r in rows if r["execution_authorized"] == 1
                      and r["market_scope"] == "FUTURES_LINEAR_USDT_PERPETUAL"]
        times = [_dt(r["exchange_ts"]) for r in authorized]
        gaps = [(b-a).total_seconds() for a,b in zip(times, times[1:])]
        ages = [float(r["exchange_age_seconds"]) for r in authorized]
        depth_ok = [r for r in authorized
                    if r["bid_levels"] >= min_depth and r["ask_levels"] >= min_depth]
        duration = (times[-1]-times[0]).total_seconds() if len(times) > 1 else 0.0
        expected_count = (duration / expected_interval + 1) if duration > 0 else float(len(times))
        result["symbols"][symbol.upper()] = {
            "total_metadata_rows": len(rows),
            "authorized_futures_snapshots": len(authorized),
            "revoked_or_non_futures_rows": len(rows)-len(authorized),
            "first_exchange_ts": times[0].isoformat() if times else None,
            "last_exchange_ts": times[-1].isoformat() if times else None,
            "observed_span_seconds": round(duration, 3),
            "median_interval_seconds": round(statistics.median(gaps), 3) if gaps else None,
            "p95_interval_seconds": round(sorted(gaps)[min(len(gaps)-1, int(0.95*(len(gaps)-1)))], 3) if gaps else None,
            "max_gap_seconds": round(max(gaps), 3) if gaps else None,
            "gaps_over_threshold": sum(g > max_gap for g in gaps),
            "sampling_density_estimate": round(min(1.0, len(times)/expected_count), 4) if expected_count else 0.0,
            "mean_exchange_age_seconds": round(statistics.mean(ages), 3) if ages else None,
            "max_exchange_age_seconds": round(max(ages), 3) if ages else None,
            "p95_exchange_age_seconds": round(sorted(ages)[min(len(ages)-1, int(0.95*(len(ages)-1)))], 3) if ages else None,
            "snapshots_with_min_depth_both_sides": len(depth_ok),
            "depth_coverage_ratio": round(len(depth_ok)/len(authorized), 4) if authorized else 0.0,
            "min_bid_levels": min((r["bid_levels"] for r in authorized), default=0),
            "min_ask_levels": min((r["ask_levels"] for r in authorized), default=0),
            "temporal_gate_pass": bool(len(authorized) >= 2 and duration >= min_span_hours * 3600
                                      and max(gaps, default=float("inf")) <= max_gap),
            "depth_gate_pass": bool(authorized and len(depth_ok) == len(authorized)),
        }
    db.close()
    result["overall"] = {
        "all_symbols_have_authorized_data": all(v["authorized_futures_snapshots"] > 0 for v in result["symbols"].values()),
        "all_symbols_temporal_gate_pass": all(v["temporal_gate_pass"] for v in result["symbols"].values()),
        "all_symbols_depth_gate_pass": all(v["depth_gate_pass"] for v in result["symbols"].values()),
        "strategy_promotion_eligible": False,
        "reason": "Coverage audit only; REST snapshots do not establish sequence continuity or strategy edge.",
    }
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="runtime/state/research_90d_clean.sqlite3")
    parser.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,DOGEUSDT")
    parser.add_argument("--expected-interval-seconds", type=float, default=10.0)
    parser.add_argument("--max-gap-seconds", type=float, default=30.0)
    parser.add_argument("--min-depth", type=int, default=50)
    parser.add_argument("--min-span-hours", type=float, default=1.0)
    parser.add_argument("--output", default="runtime/state/futures_l2_continuity_latest.json")
    args = parser.parse_args()
    if args.expected_interval_seconds <= 0 or args.max_gap_seconds <= 0 or args.min_depth < 1 or args.min_span_hours < 0:
        parser.error("thresholds must be positive")
    report = build_report(args.database, [s.strip() for s in args.symbols.split(",") if s.strip()],
                          args.expected_interval_seconds, args.max_gap_seconds, args.min_depth,
                          args.min_span_hours)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    print(f"\
Saved: {output}")
    return 0 if report["overall"]["all_symbols_have_authorized_data"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
