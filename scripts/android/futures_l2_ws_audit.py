#!/usr/bin/env python3
"""Audit Bitget Futures books50 WebSocket sequence, freshness, depth and history coverage."""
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
        raise ValueError(f"timezone-naive timestamp: {value}")
    return parsed.astimezone(timezone.utc)


def build_report(database: str, symbols: list[str], max_age_seconds: float = 10.0,
                 min_depth: int = 50, expected_interval_seconds: float = 2.0,
                 max_gap_seconds: float = 10.0, min_span_hours: float = 1.0) -> dict:
    now = datetime.now(timezone.utc)
    db = sqlite3.connect(database)
    db.row_factory = sqlite3.Row
    result = {
        "generated_at": now.isoformat(),
        "source": "bitget_linear_ws",
        "channel": "books50",
        "endpoint": "wss://ws.bitget.com/v3/ws/public",
        "market_scope": "FUTURES_LINEAR_USDT_PERPETUAL",
        "sequence_policy": "snapshot_then_pseq_seq_continuity; reconnect_and_resnapshot_on_gap",
        "thresholds": {
            "max_quote_age_seconds": max_age_seconds,
            "min_depth_per_side": min_depth,
            "expected_interval_seconds": expected_interval_seconds,
            "max_gap_seconds": max_gap_seconds,
            "min_span_hours": min_span_hours,
        },
        "symbols": {},
    }
    for symbol in symbols:
        events = db.execute("""
            SELECT action,seq,pseq,sequence_valid,reason,receive_ts
            FROM futures_l2_ws_sequence_events
            WHERE symbol=? AND source='bitget_linear_ws' AND receive_ts<=?
            ORDER BY receive_ts
        """, (symbol.upper(), now.isoformat())).fetchall()
        snapshots = [e for e in events if e["action"] == "snapshot" and e["sequence_valid"] == 1]
        last_snapshot = snapshots[-1] if snapshots else None
        after_snapshot = [e for e in events if last_snapshot and e["receive_ts"] >= last_snapshot["receive_ts"]]
        invalid_after_snapshot = [e for e in after_snapshot if e["sequence_valid"] != 1]
        latest_event = events[-1] if events else None

        rows = db.execute("""
            SELECT m.exchange_ts,m.receive_ts,m.exchange_age_seconds,
                   m.execution_authorized,
                   SUM(CASE WHEN l.side='bid' THEN 1 ELSE 0 END) bid_levels,
                   SUM(CASE WHEN l.side='ask' THEN 1 ELSE 0 END) ask_levels
            FROM futures_l2_snapshot_metadata m
            LEFT JOIN order_book_levels l
              ON l.symbol=m.symbol AND l.timestamp=m.exchange_ts AND l.source=m.source
            WHERE m.symbol=? AND m.source='bitget_linear_ws' AND m.receive_ts<=?
            GROUP BY m.symbol,m.exchange_ts,m.receive_ts,m.exchange_age_seconds,m.execution_authorized
            ORDER BY m.exchange_ts
        """, (symbol.upper(), now.isoformat())).fetchall()
        authorized = [r for r in rows if r["execution_authorized"] == 1]
        ages = [float(r["exchange_age_seconds"]) for r in authorized]
        depth_ok = [r for r in authorized if (r["bid_levels"] or 0) >= min_depth
                    and (r["ask_levels"] or 0) >= min_depth]
        exchange_times = [_dt(r["exchange_ts"]) for r in authorized]
        receive_times = [_dt(r["receive_ts"]) for r in authorized]
        gaps = [(b-a).total_seconds() for a, b in zip(exchange_times, exchange_times[1:])]
        span = (exchange_times[-1] - exchange_times[0]).total_seconds() if len(exchange_times) > 1 else 0.0
        expected_count = span / expected_interval_seconds + 1 if span > 0 else float(len(exchange_times))
        latest_quote_age = (now - exchange_times[-1]).total_seconds() if exchange_times else None
        latest_receive_age = (now - receive_times[-1]).total_seconds() if receive_times else None

        sequence_pass = bool(last_snapshot and not invalid_after_snapshot
                             and latest_event and latest_event["sequence_valid"] == 1)
        freshness_pass = bool(
            latest_quote_age is not None and 0 <= latest_quote_age <= max_age_seconds
            and latest_receive_age is not None and 0 <= latest_receive_age <= max_age_seconds
        )
        depth_pass = bool(authorized and len(depth_ok) == len(authorized))
        temporal_coverage_pass = bool(
            len(authorized) >= 2
            and span >= min_span_hours * 3600
            and max(gaps, default=float("inf")) <= max_gap_seconds
        )
        result["symbols"][symbol.upper()] = {
            "sequence_events": len(events),
            "valid_events": sum(e["sequence_valid"] == 1 for e in events),
            "invalid_events_total": sum(e["sequence_valid"] != 1 for e in events),
            "last_snapshot_receive_ts": last_snapshot["receive_ts"] if last_snapshot else None,
            "invalid_events_after_last_snapshot": len(invalid_after_snapshot),
            "latest_event_receive_ts": latest_event["receive_ts"] if latest_event else None,
            "authorized_persisted_snapshots": len(authorized),
            "first_persisted_exchange_ts": exchange_times[0].isoformat() if exchange_times else None,
            "last_persisted_exchange_ts": exchange_times[-1].isoformat() if exchange_times else None,
            "persisted_span_seconds": round(span, 3),
            "median_persist_interval_seconds": round(statistics.median(gaps), 3) if gaps else None,
            "p95_persist_interval_seconds": round(sorted(gaps)[min(len(gaps)-1, int(.95*(len(gaps)-1)))], 3) if gaps else None,
            "max_persist_gap_seconds": round(max(gaps), 3) if gaps else None,
            "gaps_over_threshold": sum(g > max_gap_seconds for g in gaps),
            "sampling_density_estimate": round(min(1.0, len(authorized)/expected_count), 4) if expected_count else 0.0,
            "latest_quote_age_seconds": round(latest_quote_age, 3) if latest_quote_age is not None else None,
            "latest_snapshot_receive_age_seconds": round(latest_receive_age, 3) if latest_receive_age is not None else None,
            "mean_exchange_age_seconds": round(statistics.mean(ages), 3) if ages else None,
            "p95_exchange_age_seconds": round(sorted(ages)[min(len(ages)-1, int(.95*(len(ages)-1)))], 3) if ages else None,
            "depth_coverage_ratio": round(len(depth_ok)/len(authorized), 4) if authorized else 0.0,
            "sequence_integrity_pass": sequence_pass,
            "freshness_pass": freshness_pass,
            "depth_pass": depth_pass,
            "temporal_coverage_pass": temporal_coverage_pass,
            "execution_data_gate_pass": sequence_pass and freshness_pass and depth_pass,
            "historical_capture_gate_pass": sequence_pass and depth_pass and temporal_coverage_pass,
        }
    db.close()
    result["overall"] = {
        "all_symbols_sequence_integrity_pass": all(v["sequence_integrity_pass"] for v in result["symbols"].values()),
        "all_symbols_freshness_pass": all(v["freshness_pass"] for v in result["symbols"].values()),
        "all_symbols_depth_pass": all(v["depth_pass"] for v in result["symbols"].values()),
        "execution_data_gate_pass": all(v["execution_data_gate_pass"] for v in result["symbols"].values()),
        "historical_capture_gate_pass": all(v["historical_capture_gate_pass"] for v in result["symbols"].values()),
        "strategy_promotion_eligible": False,
        "reason": "Sequence/depth/freshness and capture coverage audit only; no strategy edge or live execution authorization.",
    }
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--database", default="runtime/state/research_90d_clean.sqlite3")
    ap.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,DOGEUSDT")
    ap.add_argument("--max-age-seconds", type=float, default=10.0)
    ap.add_argument("--min-depth", type=int, default=50)
    ap.add_argument("--expected-interval-seconds", type=float, default=2.0)
    ap.add_argument("--max-gap-seconds", type=float, default=10.0)
    ap.add_argument("--min-span-hours", type=float, default=1.0)
    ap.add_argument("--output", default="runtime/state/futures_l2_ws_audit_latest.json")
    args = ap.parse_args()
    if (args.max_age_seconds <= 0 or args.min_depth < 1
            or args.expected_interval_seconds <= 0 or args.max_gap_seconds <= 0
            or args.min_span_hours < 0):
        ap.error("age, depth, interval and gap thresholds must be positive; span must be nonnegative")
    report = build_report(
        args.database, [s.strip() for s in args.symbols.split(",") if s.strip()],
        args.max_age_seconds, args.min_depth, args.expected_interval_seconds,
        args.max_gap_seconds, args.min_span_hours,
    )
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    print(f"Saved: {path}")
    return 0 if report["overall"]["execution_data_gate_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
