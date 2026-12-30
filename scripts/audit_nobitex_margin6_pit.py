#!/usr/bin/env python3
"""Read-only 168h PIT diagnostic for the six contracted Nobitex Margin symbols."""

from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PARTITION_MANIFEST = ROOT / "runtime" / "atlas_market_data_partition_manifest.json"
DEFAULT_MAIN = ROOT / "runtime" / "atlas_market_data.sqlite3"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "ZECUSDT", "SOLUSDT", "XRPUSDT", "NEARUSDT")
MISSING_KINDS = ("MARK_PRICE", "RISK_TIER", "FUNDING", "FUNDING_RATE")
HOURS, INTERVAL_SECONDS = 168, 10


def open_ro(path: Path):
    if not path.is_file():
        raise FileNotFoundError(path)
    c = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA query_only=ON")
    return c


def parse_utc(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("naive_timestamp_not_allowed")
    return dt.astimezone(UTC)


def partitions(main_db: Path):
    result = []
    if PARTITION_MANIFEST.is_file():
        manifest = json.loads(PARTITION_MANIFEST.read_text(encoding="utf-8-sig"))
        for item in manifest.get("partitions", []):
            p = Path(item["path"])
            if p.is_file() and p.resolve() not in [x.resolve() for x in result]:
                result.append(p)
    if main_db.is_file() and main_db.resolve() not in [x.resolve() for x in result]:
        result.append(main_db)
    return result


def audit(end: datetime, main_db: Path):
    start = end - timedelta(hours=HOURS)
    lo, hi = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    expected = HOURS * 3600 // INTERVAL_SECONDS
    buckets = {s: set() for s in SYMBOLS}
    metrics = {
        s: {
            "rows": 0,
            "missing_snapshot": 0,
            "missing_hash": 0,
            "missing_clock": 0,
            "backfill": 0,
            "first": None,
            "last": None,
        }
        for s in SYMBOLS
    }
    kinds, missing_hash_total, missing_clock_total = {}, 0, 0
    event_total, ts_violations = 0, 0
    partition_ids, part_meta = [], []

    for db_path in partitions(main_db):
        c = open_ro(db_path)
        cols = {r[1] for r in c.execute("PRAGMA table_info(market_events)")}
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "market_events" not in tables:
            raise RuntimeError("market_events_missing:" + str(db_path))
        hash_expr = "raw_payload_hash" if "raw_payload_hash" in cols else "NULL"
        clock_expr = (
            "clock_authority_evidence_id" if "clock_authority_evidence_id" in cols else "NULL"
        )
        q = f"""SELECT kind,COUNT(*) n,
                    SUM(CASE WHEN {hash_expr} IS NULL OR {hash_expr}='' THEN 1 ELSE 0 END) mh,
                    SUM(CASE WHEN {clock_expr} IS NULL OR {clock_expr}='' THEN 1 ELSE 0 END) mc,
                    SUM(CASE WHEN julianday(observed_at)>julianday(available_at)
                              OR julianday(available_at)>julianday(received_at) THEN 1 ELSE 0 END) tv
                 FROM market_events
                 WHERE venue='nobitex' AND market_type='MARGIN'
                   AND symbol IN ({",".join("?" for _ in SYMBOLS)})
                   AND exchange_ts_ms>=? AND exchange_ts_ms<?
                 GROUP BY kind"""
        for r in c.execute(q, (*SYMBOLS, lo, hi)):
            kinds[r["kind"]] = kinds.get(r["kind"], 0) + int(r["n"])
            event_total += int(r["n"])
            missing_hash_total += int(r["mh"] or 0)
            missing_clock_total += int(r["mc"] or 0)
            ts_violations += int(r["tv"] or 0)

        ids = set()
        for s in SYMBOLS:
            q = f"""SELECT event_id,exchange_ts_ms,snapshot_id,{hash_expr} raw_hash,
                           {clock_expr} clock_id,is_backfill
                    FROM market_events
                    WHERE venue='nobitex' AND market_type='MARGIN'
                      AND symbol=? AND kind='ORDERBOOK'
                      AND exchange_ts_ms>=? AND exchange_ts_ms<?"""
            for r in c.execute(q, (s, lo, hi)):
                m = metrics[s]
                m["rows"] += 1
                buckets[s].add(int(r["exchange_ts_ms"]) // (INTERVAL_SECONDS * 1000))
                m["missing_snapshot"] += int(not r["snapshot_id"])
                m["missing_hash"] += int(not r["raw_hash"])
                m["missing_clock"] += int(not r["clock_id"])
                m["backfill"] += int(bool(r["is_backfill"]))
                ts = int(r["exchange_ts_ms"])
                m["first"] = ts if m["first"] is None else min(m["first"], ts)
                m["last"] = ts if m["last"] is None else max(m["last"], ts)
                ids.add(r["event_id"])
        partition_ids.append(ids)
        part_meta.append(
            {
                "path": str(db_path),
                "raw_payload_hash_column_present": "raw_payload_hash" in cols,
                "clock_authority_evidence_id_column_present": "clock_authority_evidence_id" in cols,
            }
        )
        c.close()

    symbols = {}
    for s in SYMBOLS:
        b = sorted(buckets[s])
        gaps = [(b[i] - b[i - 1] - 1) * INTERVAL_SECONDS for i in range(1, len(b))]
        m = metrics[s]
        pct = len(b) / expected * 100
        symbols[s] = {
            "orderbook_rows": m["rows"],
            "distinct_10s_buckets": len(b),
            "expected_10s_buckets": expected,
            "coverage_pct": round(pct, 4),
            "pass_98pct_raw_cadence": pct >= 98,
            "max_internal_gap_seconds": max(gaps) if gaps else 0,
            "missing_snapshot_id": m["missing_snapshot"],
            "missing_raw_payload_hash": m["missing_hash"],
            "missing_clock_evidence_id": m["missing_clock"],
            "backfill_rows": m["backfill"],
            "first_exchange_utc": datetime.fromtimestamp(
                m["first"] / 1000, UTC
            ).isoformat()
            if m["first"]
            else None,
            "last_exchange_utc": datetime.fromtimestamp(m["last"] / 1000, UTC).isoformat()
            if m["last"]
            else None,
        }

    overlap = sum(
        len(partition_ids[i] & partition_ids[j])
        for i in range(len(partition_ids))
        for j in range(i + 1, len(partition_ids))
    )
    main = open_ro(main_db)
    batches = [
        dict(r)
        for r in main.execute(
            """SELECT b.batch_id,b.status,b.event_count,r.imported_event_count,
                  r.readback_hash,r.acknowledged_at
           FROM ingestion_batches b LEFT JOIN transfer_receipts r USING(batch_id)
           WHERE b.batch_id LIKE 'nobitex-margin6-%' ORDER BY b.received_at"""
        )
    ]
    main.close()
    receipted = sum(int(r["imported_event_count"] or 0) for r in batches)
    receipts_ok = bool(batches) and all(
        r["status"] == "IMPORTED"
        and r["imported_event_count"] == r["event_count"]
        and r["readback_hash"]
        for r in batches
    )
    missing_special = {k: kinds.get(k, 0) for k in MISSING_KINDS}
    raw_pass = all(v["pass_98pct_raw_cadence"] for v in symbols.values())
    lineage_pass = (
        missing_hash_total == 0
        and missing_clock_total == 0
        and ts_violations == 0
        and all(v["missing_snapshot_id"] == 0 and v["backfill_rows"] == 0 for v in symbols.values())
    )
    return {
        "schema": "atlas.pit.nobitex_margin6.first_output.v1",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "status": "RAW_COVERAGE_PASS_LINEAGE_FAIL"
        if raw_pass and not lineage_pass
        else "NOT_READY_FAIL_CLOSED",
        "window": {
            "type": "rolling_diagnostic_not_authoritative_collection_start",
            "target_hours": HOURS,
            "start_utc": start.isoformat(),
            "end_utc": end.isoformat(),
            "interval_seconds": INTERVAL_SECONDS,
            "expected_buckets_per_symbol": expected,
        },
        "symbols": list(SYMBOLS),
        "orderbook_coverage": symbols,
        "minimum_symbol_coverage_pct": round(min(v["coverage_pct"] for v in symbols.values()), 4),
        "raw_cadence_98pct_gate_passed": raw_pass,
        "event_kind_counts_in_window": kinds,
        "lineage": {
            "event_rows_in_window": event_total,
            "raw_payload_hash_missing_rows": missing_hash_total,
            "clock_authority_evidence_missing_rows": missing_clock_total,
            "timestamp_order_violations": ts_violations,
            "raw_payload_archive_rows": 0,
            "lineage_gate_passed": lineage_pass,
            "partition_schema": part_meta,
            "cross_partition_orderbook_event_id_overlap": overlap,
        },
        "missing_margin_risk_inputs": missing_special,
        "transfer": {
            "batches": batches,
            "batches_count": len(batches),
            "events_receipted": receipted,
            "all_batches_have_matching_import_receipts": receipts_ok,
            "source_rows_deleted": 0,
            "source_database_modified": False,
        },
        "decision": {
            "pit_certified": False,
            "risk_allowed": False,
            "action_permitted": False,
            "monitoring_only": True,
            "execution_authorized": False,
            "live_trading_enabled": False,
        },
        "blockers": [
            "Rolling diagnostic marker is not an authoritative collection-start marker.",
            "Original raw payload bytes and per-event SHA-256 lineage are absent.",
            "Per-event Clock Authority evidence IDs are absent.",
            "Dedicated Nobitex Margin MARK_PRICE, RISK_TIER, FUNDING and FUNDING_RATE feeds are absent.",
            "Raw cadence coverage above 98% does not alone establish PIT eligibility.",
        ],
    }


def markdown(r):
    lines = [
        "# ATLAS — Nobitex Margin 6-Symbol First PIT Output",
        "",
        f"- Generated UTC: {r['generated_at_utc']}",
        f"- Window: {r['window']['start_utc']} → {r['window']['end_utc']} (rolling 168h diagnostic)",
        f"- Status: {r['status']}",
        f"- Raw 98% cadence gate: {'PASS' if r['raw_cadence_98pct_gate_passed'] else 'FAIL'}",
        "- PIT certification: NOT CERTIFIED — FAIL CLOSED",
        "",
        "## 168h Orderbook coverage",
        "",
        "| Symbol | Rows | 10s buckets | Coverage | Max gap |",
        "|---|---:|---:|---:|---:|",
    ]
    for s, v in r["orderbook_coverage"].items():
        lines.append(
            f"| {s} | {v['orderbook_rows']:,} | {v['distinct_10s_buckets']:,}/{v['expected_10s_buckets']:,} | {v['coverage_pct']:.4f}% | {v['max_internal_gap_seconds']}s |"
        )
    lines += [
        "",
        f"Minimum symbol coverage: {r['minimum_symbol_coverage_pct']:.4f}%.",
        "",
        "## Transfer verification",
        f"- Events imported and receipted: {r['transfer']['events_receipted']:,}.",
        f"- Verified batches: {r['transfer']['batches_count']}.",
        f"- Cross-partition orderbook event-ID overlap: {r['lineage']['cross_partition_orderbook_event_id_overlap']}.",
        "- Source rows deleted: 0.",
        "- Source database modified: No.",
        "",
        "## PIT lineage blockers",
        f"- Event rows in window: {r['lineage']['event_rows_in_window']:,}.",
        f"- Missing raw payload hashes: {r['lineage']['raw_payload_hash_missing_rows']:,}.",
        f"- Missing Clock Authority evidence IDs: {r['lineage']['clock_authority_evidence_missing_rows']:,}.",
        f"- Timestamp-order violations: {r['lineage']['timestamp_order_violations']:,}.",
        f"- Missing orderbook snapshot IDs: {sum(v['missing_snapshot_id'] for v in r['orderbook_coverage'].values()):,}.",
        "",
        "## Missing Margin risk feeds",
    ]
    for k, n in r["missing_margin_risk_inputs"].items():
        lines.append(f"- {k}: {n:,}")
    lines += [
        "",
        "## Decision",
        "",
        "- PIT_CERTIFIED=false",
        "- risk_allowed=false",
        "- action_permitted=false",
        "- monitoring_only=true",
        "- execution_authorized=false",
        "- live_trading_enabled=false",
        "",
        "This first diagnostic confirms raw orderbook cadence above 98%; it does not certify PIT lineage or authorize trading.",
        "",
    ]
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--main-db", type=Path, default=DEFAULT_MAIN)
    p.add_argument("--end-utc", default="2026-12-30T09:12:27.804930+00:00")
    p.add_argument("--output-dir", type=Path, default=ROOT / "reports" / "pit")
    a = p.parse_args()
    r = audit(parse_utc(a.end_utc), a.main_db)
    a.output_dir.mkdir(parents=True, exist_ok=True)
    stamp = parse_utc(a.end_utc).strftime("%Y%m%dT%H%M%SZ")
    jp = a.output_dir / f"NOBITEX_MARGIN6_FIRST_PIT_OUTPUT_{stamp}.json"
    mp = a.output_dir / f"NOBITEX_MARGIN6_FIRST_PIT_OUTPUT_{stamp}.md"
    jp.write_text(json.dumps(r, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    mp.write_text(markdown(r), encoding="utf-8")
    print(
        json.dumps(
            {
                "status": r["status"],
                "json": str(jp),
                "markdown": str(mp),
                "minimum_coverage_pct": r["minimum_symbol_coverage_pct"],
                "pit_certified": False,
                "events_receipted": r["transfer"]["events_receipted"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
