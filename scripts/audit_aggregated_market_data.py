from __future__ import annotations

import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = Path(os.environ.get("ATLAS_MARKET_DATA_DB", str(ROOT / "runtime" / "atlas_market_data.sqlite3"))).expanduser()
OUT = Path(os.environ.get("ATLAS_AUDIT_OUTPUT_DIR", str(ROOT / "reports" / "market-data"))).expanduser()
OUT.mkdir(parents=True, exist_ok=True)
stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
json_path = OUT / f"WINDOWS_AGGREGATED_DATA_AUDIT_{stamp}.json"
md_path = OUT / f"WINDOWS_AGGREGATED_DATA_AUDIT_{stamp}.md"
uri = "file:" + str(DB).replace("\\", "/") + "?mode=ro"
c = sqlite3.connect(uri, uri=True, timeout=60)
c.row_factory = sqlite3.Row
c.execute("PRAGMA query_only=ON")
c.execute("PRAGMA busy_timeout=60000")
c.execute("PRAGMA temp_store=MEMORY")
c.execute("PRAGMA cache_size=-65536")
now = datetime.now(UTC)


def allrows(sql, args=()):
    return [dict(r) for r in c.execute(sql, args)]


def scalar(sql, args=()):
    return c.execute(sql, args).fetchone()[0]


report = {"generated_at_utc": now.isoformat(), "database": str(DB), "read_only": True}
report["totals"] = {
    "market_events": scalar("SELECT COUNT(*) FROM market_events"),
    "distinct_event_ids": scalar("SELECT COUNT(DISTINCT event_id) FROM market_events"),
}
report["by_venue_market_kind"] = allrows(
    """SELECT venue,market_type,kind,COUNT(*) AS events,MIN(received_at) AS first_received,MAX(received_at) AS last_received FROM market_events GROUP BY venue,market_type,kind ORDER BY venue,market_type,kind"""
)
report["by_venue_symbol"] = allrows(
    """SELECT venue,market_type,symbol,COUNT(*) AS events,MIN(received_at) AS first_received,MAX(received_at) AS last_received FROM market_events GROUP BY venue,market_type,symbol ORDER BY venue,market_type,symbol"""
)
report["lineage_and_pit"] = {
    "missing_event_id": scalar(
        "SELECT COUNT(*) FROM market_events WHERE event_id IS NULL OR event_id=''"
    ),
    "missing_observed_at": scalar(
        "SELECT COUNT(*) FROM market_events WHERE observed_at IS NULL OR observed_at=''"
    ),
    "missing_available_at": scalar(
        "SELECT COUNT(*) FROM market_events WHERE available_at IS NULL OR available_at=''"
    ),
    "missing_received_at": scalar(
        "SELECT COUNT(*) FROM market_events WHERE received_at IS NULL OR received_at=''"
    ),
    "missing_source": scalar(
        "SELECT COUNT(*) FROM market_events WHERE source IS NULL OR source=''"
    ),
    "missing_payload": scalar(
        "SELECT COUNT(*) FROM market_events WHERE payload_json IS NULL OR payload_json=''"
    ),
    "missing_exchange_ts": scalar(
        "SELECT COUNT(*) FROM market_events WHERE kind IN ('CANDLE','ORDERBOOK','TICKER','TRADE_AGGREGATE','TRADE') AND exchange_ts_ms IS NULL"
    ),
    "missing_schema_version": scalar(
        "SELECT COUNT(*) FROM market_events WHERE schema_version IS NULL OR schema_version<=0"
    ),
    "backfill_rows": scalar("SELECT COUNT(*) FROM market_events WHERE COALESCE(is_backfill,0)<>0"),
    "missing_orderbook_snapshot_id": scalar(
        "SELECT COUNT(*) FROM market_events WHERE kind='ORDERBOOK' AND (snapshot_id IS NULL OR snapshot_id='')"
    ),
    "observed_after_available": scalar(
        "SELECT COUNT(*) FROM market_events WHERE julianday(observed_at)>julianday(available_at)"
    ),
    "available_after_received": scalar(
        "SELECT COUNT(*) FROM market_events WHERE julianday(available_at)>julianday(received_at)"
    ),
    "received_before_observed": scalar(
        "SELECT COUNT(*) FROM market_events WHERE julianday(received_at)<julianday(observed_at)"
    ),
    "invalid_timestamp_rows": scalar(
        "SELECT COUNT(*) FROM market_events WHERE julianday(observed_at) IS NULL OR julianday(available_at) IS NULL OR julianday(received_at) IS NULL"
    ),
}
try:
    report["lineage_and_pit"]["invalid_json_payloads"] = scalar(
        "SELECT COUNT(*) FROM market_events WHERE json_valid(payload_json)=0"
    )
except sqlite3.OperationalError as e:
    report["lineage_and_pit"]["invalid_json_payloads"] = "JSON1_UNAVAILABLE:" + str(e)
report["freshness_by_venue_kind"] = []
for r in allrows(
    """SELECT venue,market_type,kind,MAX(received_at) AS latest_received,COUNT(*) AS events FROM market_events GROUP BY venue,market_type,kind ORDER BY venue,market_type,kind"""
):
    try:
        age = (
            now - datetime.fromisoformat(r["latest_received"].replace("Z", "+00:00"))
        ).total_seconds()
    except Exception:
        age = None
    r["age_seconds"] = round(age, 3) if age is not None else None
    report["freshness_by_venue_kind"].append(r)
report["special_event_kinds"] = {
    k: scalar("SELECT COUNT(*) FROM market_events WHERE kind=?", (k,))
    for k in (
        "CANDLE",
        "MARK_PRICE",
        "RISK_TIER",
        "FUNDING",
        "QUALITY_ISSUE",
        "SYMBOL_HEALTH",
        "INSTRUMENT",
    )
}
report["quality_issue_codes"] = allrows(
    "SELECT json_extract(payload_json,'$.code') AS code,json_extract(payload_json,'$.severity') AS severity,COUNT(*) AS events FROM market_events WHERE kind='QUALITY_ISSUE' AND json_valid(payload_json)=1 GROUP BY code,severity ORDER BY events DESC"
)
report["ingestion_receipts"] = {
    "batch_count": scalar("SELECT COUNT(*) FROM ingestion_batches"),
    "event_count_sum": scalar("SELECT COALESCE(SUM(event_count),0) FROM ingestion_batches"),
    "imported_batch_count": scalar(
        "SELECT COUNT(*) FROM ingestion_batches WHERE status='IMPORTED'"
    ),
    "receipt_count": scalar("SELECT COUNT(*) FROM transfer_receipts"),
    "orphan_receipt_count": scalar(
        "SELECT COUNT(*) FROM transfer_receipts r LEFT JOIN ingestion_batches b ON b.batch_id=r.batch_id WHERE b.batch_id IS NULL"
    ),
    "receipt_event_count_sum": scalar(
        "SELECT COALESCE(SUM(imported_event_count),0) FROM transfer_receipts"
    ),
    "batches_without_receipt": scalar(
        "SELECT COUNT(*) FROM ingestion_batches b LEFT JOIN transfer_receipts r ON r.batch_id=b.batch_id WHERE r.batch_id IS NULL"
    ),
    "receipt_hash_mismatch": scalar(
        "SELECT COUNT(*) FROM ingestion_batches b JOIN transfer_receipts r ON r.batch_id=b.batch_id WHERE b.sha256<>r.sha256 OR b.byte_count<>r.byte_count"
    ),
    "receipt_missing_readback_hash": scalar(
        "SELECT COUNT(*) FROM transfer_receipts WHERE readback_hash IS NULL OR length(readback_hash)<>64"
    ),
    "receipt_event_count_mismatch": scalar(
        "SELECT COUNT(*) FROM ingestion_batches b JOIN transfer_receipts r ON r.batch_id=b.batch_id WHERE b.event_count<>r.imported_event_count"
    ),
    "non_imported_batch_count": scalar(
        "SELECT COUNT(*) FROM ingestion_batches WHERE status<>'IMPORTED'"
    ),
    "atlasall_event_count": scalar(
        "SELECT COALESCE(SUM(event_count),0) FROM ingestion_batches WHERE batch_id LIKE 'atlasall_%'"
    ),
    "atlaspost_event_count": scalar(
        "SELECT COALESCE(SUM(event_count),0) FROM ingestion_batches WHERE batch_id LIKE 'atlaspost%'"
    ),
    "batch_event_count_overhang": scalar(
        "SELECT MAX(0,(SELECT COALESCE(SUM(event_count),0) FROM ingestion_batches)-(SELECT COUNT(*) FROM market_events))"
    ),
}
report["catalog"] = {
    "instrument_count": scalar("SELECT COUNT(*) FROM instrument_catalog"),
    "by_venue_market_status": allrows(
        "SELECT venue,market_type,status,COUNT(*) AS instruments FROM instrument_catalog GROUP BY venue,market_type,status ORDER BY venue,market_type,status"
    ),
    "catalog_batch_count": scalar("SELECT COUNT(*) FROM catalog_import_batches"),
    "catalog_receipt_count": scalar("SELECT COUNT(*) FROM catalog_transfer_receipts"),
    "catalog_batches_without_receipt": scalar(
        "SELECT COUNT(*) FROM catalog_import_batches b LEFT JOIN catalog_transfer_receipts r ON r.batch_id=b.batch_id WHERE r.batch_id IS NULL"
    ),
    "catalog_receipt_mismatch": scalar(
        "SELECT COUNT(*) FROM catalog_import_batches b JOIN catalog_transfer_receipts r ON r.batch_id=b.batch_id WHERE b.sha256<>r.sha256 OR b.byte_count<>r.byte_count OR b.instrument_count<>r.imported_instrument_count OR r.readback_hash IS NULL OR length(r.readback_hash)<>64"
    ),
    "core6_batch_instrument_count": scalar(
        "SELECT COUNT(*) FROM instrument_catalog WHERE source_batch_id='atlas_catalog_core6_5venues_20261223_v1'"
    ),
    "core6_batch_by_venue": allrows(
        "SELECT venue,market_type,status,COUNT(*) AS instruments FROM instrument_catalog WHERE source_batch_id='atlas_catalog_core6_5venues_20261223_v1' GROUP BY venue,market_type,status ORDER BY venue,market_type,status"
    ),
}
# Candle continuity: event timestamps are exchange close times; sparse/non-candle streams are not judged by a fixed cadence.
candle_gaps = {}
cur = c.execute(
    "SELECT venue,symbol,json_extract(payload_json,'$.interval') AS interval,exchange_ts_ms FROM market_events WHERE kind='CANDLE' AND exchange_ts_ms IS NOT NULL AND json_valid(payload_json)=1 ORDER BY venue,symbol,interval,exchange_ts_ms"
)
prev = {}
for venue, symbol, interval, ts in cur:
    key = (venue, symbol, interval)
    try:
        unit = interval[-1]
        n = int(interval[:-1])
        expected = n * ({"m": 60000, "h": 3600000, "d": 86400000}.get(unit, 60000))
    except Exception:
        expected = 60000
    p = prev.get(key)
    if p is not None and ts > p:
        gap = ts - p
        if gap > expected * 1.5:
            entry = candle_gaps.setdefault(
                key,
                {
                    "venue": venue,
                    "symbol": symbol,
                    "interval": interval,
                    "gap_count": 0,
                    "max_gap_seconds": 0.0,
                    "expected_interval_seconds": expected / 1000,
                },
            )
            entry["gap_count"] += 1
            entry["max_gap_seconds"] = max(entry["max_gap_seconds"], gap / 1000)
    prev[key] = ts
report["candle_continuity_gaps"] = sorted(
    candle_gaps.values(), key=lambda x: (-x["gap_count"], -x["max_gap_seconds"])
)
# Orderbook sampling cadence diagnostics use each event's declared sampling interval; no fixed cadence is assumed if absent.
ob_gaps = {}
cur = c.execute(
    "SELECT venue,symbol,received_at,exchange_ts_ms,json_extract(payload_json,'$.sampling_interval_ms') AS sample_ms FROM market_events WHERE kind='ORDERBOOK' AND json_valid(payload_json)=1 ORDER BY venue,symbol,received_at"
)
prev = {}
for venue, symbol, received, exms, sample in cur:
    key = (venue, symbol)
    try:
        current = datetime.fromisoformat(received.replace("Z", "+00:00")).timestamp()
    except Exception:
        continue
    if key in prev:
        delta = current - prev[key][0]
        expected = (sample or prev[key][1] or 0) / 1000
        if expected > 0 and delta > expected * 2.5:
            e = ob_gaps.setdefault(
                key,
                {
                    "venue": venue,
                    "symbol": symbol,
                    "gap_count": 0,
                    "max_gap_seconds": 0.0,
                    "declared_interval_seconds": expected,
                },
            )
            e["gap_count"] += 1
            e["max_gap_seconds"] = max(e["max_gap_seconds"], delta)
    prev[key] = (current, sample or 0)
report["orderbook_sampling_gaps"] = sorted(
    ob_gaps.values(), key=lambda x: (-x["gap_count"], -x["max_gap_seconds"])
)
# Sequence-valid flags and snapshot_id consistency diagnostics.
try:
    report["orderbook_sequence_invalid"] = scalar(
        "SELECT COUNT(*) FROM market_events WHERE kind='ORDERBOOK' AND json_valid(payload_json)=1 AND json_extract(payload_json,'$.sequence_valid')=0 AND source<>'mexc.rest.fallback_orderbook.v1'"
    )
    report["orderbook_rest_fallback_unsequenced"] = scalar(
        "SELECT COUNT(*) FROM market_events WHERE kind='ORDERBOOK' AND source='mexc.rest.fallback_orderbook.v1' AND json_valid(payload_json)=1 AND json_extract(payload_json,'$.sequence_valid')=0"
    )
    report["orderbook_sequence_invalid_by_source"] = allrows(
        "SELECT venue,source,COUNT(*) AS events FROM market_events WHERE kind='ORDERBOOK' AND json_valid(payload_json)=1 AND json_extract(payload_json,'$.sequence_valid')=0 GROUP BY venue,source ORDER BY events DESC"
    )
except sqlite3.OperationalError:
    report["orderbook_sequence_invalid"] = "UNAVAILABLE"
    report["orderbook_rest_fallback_unsequenced"] = "UNAVAILABLE"
    report["orderbook_sequence_invalid_by_source"] = []
report["timestamp_violation_breakdown"] = (
    allrows("""SELECT venue,market_type,kind,source,COUNT(*) AS events,
 SUM(julianday(observed_at)>julianday(available_at)) AS observed_after_available,
 SUM(julianday(available_at)>julianday(received_at)) AS available_after_received,
 SUM(julianday(received_at)<julianday(observed_at)) AS received_before_observed
 FROM market_events WHERE julianday(observed_at)>julianday(available_at)
 OR julianday(available_at)>julianday(received_at) OR julianday(received_at)<julianday(observed_at)
 GROUP BY venue,market_type,kind,source ORDER BY events DESC""")
)
report["market_data_meta"] = allrows(
    "SELECT key,value,updated_at FROM market_data_meta ORDER BY key"
)
report["other_aggregated_tables"] = {
    "candles": {
        "rows": scalar("SELECT COUNT(*) FROM candles"),
        "symbols": scalar("SELECT COUNT(DISTINCT symbol) FROM candles"),
        "symbol_timeframes": allrows(
            "SELECT symbol,timeframe,COUNT(*) AS rows,MIN(timestamp) AS first_timestamp,MAX(timestamp) AS last_timestamp,MIN(source) AS source FROM candles GROUP BY symbol,timeframe ORDER BY symbol,timeframe"
        ),
        "missing_ohlcv": scalar(
            "SELECT COUNT(*) FROM candles WHERE open IS NULL OR high IS NULL OR low IS NULL OR close IS NULL OR volume IS NULL"
        ),
        "missing_source": scalar("SELECT COUNT(*) FROM candles WHERE source IS NULL OR source=''"),
    },
    "candle_evidence": {
        "rows": scalar("SELECT COUNT(*) FROM candle_evidence"),
        "by_status": allrows(
            "SELECT evidence_status,COUNT(*) AS rows FROM candle_evidence GROUP BY evidence_status ORDER BY evidence_status"
        ),
        "missing_lineage": scalar(
            "SELECT COUNT(*) FROM candle_evidence WHERE source_event_id IS NULL OR source_event_id='' OR origin IS NULL OR origin='' OR source_endpoint IS NULL OR source_endpoint=''"
        ),
        "missing_timestamps": scalar(
            "SELECT COUNT(*) FROM candle_evidence WHERE observed_at IS NULL OR available_at IS NULL OR received_at IS NULL"
        ),
        "timestamp_order_violations": scalar(
            "SELECT COUNT(*) FROM candle_evidence WHERE julianday(observed_at)>julianday(available_at) OR julianday(available_at)>julianday(received_at)"
        ),
    },
    "raw_payload_archive": {
        "rows": scalar("SELECT COUNT(*) FROM raw_payload_archive"),
        "bytes": scalar("SELECT COALESCE(SUM(byte_length),0) FROM raw_payload_archive"),
        "byte_length_mismatches": scalar(
            "SELECT COUNT(*) FROM raw_payload_archive WHERE byte_length<>length(payload)"
        ),
        "by_provider": allrows(
            "SELECT provider,COUNT(*) AS rows,COALESCE(SUM(byte_length),0) AS bytes,MIN(received_at) AS first_received,MAX(received_at) AS last_received FROM raw_payload_archive GROUP BY provider ORDER BY provider"
        ),
    },
    "schema_migrations": {
        "count": scalar("SELECT COUNT(*) FROM schema_migrations"),
        "latest_version": scalar("SELECT COALESCE(MAX(version),0) FROM schema_migrations"),
    },
}

# Avoid a long-lived full integrity scan on the live WAL database.
report["sqlite_quick_check"] = "NOT_RUN_LIVE_DB_SAFETY"
# Fail-closed assessment; data completeness does not imply PIT certification or trading authorization.
critical = []
for key in (
    "missing_event_id",
    "missing_observed_at",
    "missing_available_at",
    "missing_received_at",
    "missing_source",
    "missing_payload",
    "observed_after_available",
    "available_after_received",
    "received_before_observed",
    "invalid_timestamp_rows",
    "invalid_json_payloads",
):
    v = report["lineage_and_pit"].get(key)
    if isinstance(v, int) and v > 0:
        critical.append(f"{key}={v}")
if (
    report["ingestion_receipts"]["batches_without_receipt"]
    or report["ingestion_receipts"]["orphan_receipt_count"]
    or report["ingestion_receipts"]["receipt_hash_mismatch"]
    or report["ingestion_receipts"]["receipt_missing_readback_hash"]
    or report["ingestion_receipts"]["receipt_event_count_mismatch"]
    or report["ingestion_receipts"]["non_imported_batch_count"]
):
    critical.append("ingestion_receipt_integrity_mismatch")
if report["totals"]["market_events"] != report["totals"]["distinct_event_ids"]:
    critical.append("duplicate_or_null_event_ids")
if report["lineage_and_pit"]["backfill_rows"]:
    critical.append("backfill_rows_present")
for key in ("missing_exchange_ts", "missing_schema_version", "missing_orderbook_snapshot_id"):
    if report["lineage_and_pit"].get(key, 0):
        critical.append(f"{key}={report['lineage_and_pit'][key]}")
if (
    isinstance(report.get("orderbook_sequence_invalid"), int)
    and report["orderbook_sequence_invalid"] > 0
):
    critical.append(f"orderbook_sequence_invalid={report['orderbook_sequence_invalid']}")
if (
    report["catalog"]["catalog_batches_without_receipt"]
    or report["catalog"]["catalog_receipt_mismatch"]
):
    critical.append("catalog_receipt_integrity_mismatch")
if report["catalog"]["core6_batch_instrument_count"] != 30:
    critical.append("core6_catalog_instrument_count_mismatch")
core6_counts = {}
for row in report["catalog"]["core6_batch_by_venue"]:
    core6_counts[row["venue"]] = core6_counts.get(row["venue"], 0) + row["instruments"]
if core6_counts != {"bitget": 6, "bybit": 6, "gate": 6, "mexc": 6, "kucoin": 6}:
    critical.append(
        "core6_catalog_venue_scope_mismatch:" + json.dumps(core6_counts, sort_keys=True)
    )
pit_blockers = [
    k + "_MISSING"
    for k in ("MARK_PRICE", "RISK_TIER", "FUNDING")
    if report["special_event_kinds"].get(k, 0) == 0
]
warnings = []
if report["ingestion_receipts"]["batch_event_count_overhang"]:
    warnings.append(
        "batch_manifest_event_count_exceeds_unique_market_events:"
        + str(report["ingestion_receipts"]["batch_event_count_overhang"])
    )
if (
    report["other_aggregated_tables"]["candles"]["rows"] == 0
    and report["special_event_kinds"].get("CANDLE", 0) > 0
):
    warnings.append("normalized_candles_table_empty_events_exist_in_market_events")
if (
    report["other_aggregated_tables"]["candle_evidence"]["rows"] == 0
    and report["special_event_kinds"].get("CANDLE", 0) > 0
):
    warnings.append("candle_evidence_table_empty")
if report["other_aggregated_tables"]["raw_payload_archive"]["rows"] == 0:
    warnings.append("raw_payload_archive_empty")
report["assessment"] = {
    "status": "FAIL_CLOSED" if critical else "DATA_AUDIT_PASS_PIT_NOT_CERTIFIED",
    "critical_findings": critical,
    "warnings": warnings,
    "pit_blockers": pit_blockers,
    "pit_certified": False,
    "live_trading_authorized": False,
    "note": "A successful data aggregation audit does not certify PIT coverage, Mark Price/Risk Tier/Funding completeness, or trading readiness.",
}
json_path.write_text(
    json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
)
lines = [
    "# Windows Aggregated Market Data Audit",
    "",
    f"Generated (UTC): {report['generated_at_utc']}",
    f"Database: `{DB}`",
    "",
    f"**Audit status:** {report['assessment']['status']}",
    f"**Total market events:** {report['totals']['market_events']:,}",
    f"**SQLite quick_check:** {report['sqlite_quick_check']}",
    "",
    "## PIT / lineage checks",
    "",
]
for k, v in report["lineage_and_pit"].items():
    lines.append(f"- {k}: {v:,}" if isinstance(v, int) else f"- {k}: {v}")
lines += ["", "## Ingestion receipts", ""]
for k, v in report["ingestion_receipts"].items():
    lines.append(f"- {k}: {v:,}" if isinstance(v, int) else f"- {k}: {v}")
lines += [
    "",
    "## Instrument catalog",
    "",
    f"- Total instruments in catalog: {report['catalog']['instrument_count']:,}",
    f"- Core-6 transfer batch instruments: {report['catalog']['core6_batch_instrument_count']:,}",
    f"- Import batches: {report['catalog']['catalog_batch_count']:,}",
    f"- Receipts: {report['catalog']['catalog_receipt_count']:,}",
    "",
]
for r in report["catalog"]["by_venue_market_status"]:
    lines.append(f"- {r['venue']} / {r['market_type']} / {r['status']}: {r['instruments']}")
lines += [
    "",
    "## Event distribution",
    "",
    "| Venue | Market | Kind | Events | First received | Last received |",
    "|---|---|---|---:|---|---|",
]
for r in report["by_venue_market_kind"]:
    lines.append(
        f"| {r['venue']} | {r['market_type']} | {r['kind']} | {r['events']:,} | {r['first_received']} | {r['last_received']} |"
    )
lines += [
    "",
    "## Symbol coverage",
    "",
    "| Venue | Market | Symbol | Events | First received | Last received |",
    "|---|---|---|---:|---|---|",
]
for r in report["by_venue_symbol"]:
    lines.append(
        f"| {r['venue']} | {r['market_type']} | {r['symbol']} | {r['events']:,} | {r['first_received']} | {r['last_received']} |"
    )
lines += ["", "## Fresh event counts by feed", ""]
for k, v in report.get("futures_fresh_by_kind", {}).items():
    lines.append(f"- Futures {k}: {v}/30 fresh")
lines += [
    "",
    "## Freshness",
    "",
    "| Venue | Market | Kind | Latest received | Age (s) | Events |",
    "|---|---|---|---|---:|---:|",
]
for r in report["freshness_by_venue_kind"]:
    lines.append(
        f"| {r['venue']} | {r['market_type']} | {r['kind']} | {r['latest_received']} | {r['age_seconds']} | {r['events']:,} |"
    )
lines += ["", "## Candle continuity gaps", ""]
for r in report["candle_continuity_gaps"][:100]:
    lines.append(
        f"- {r['venue']} {r['symbol']} {r['interval']}: {r['gap_count']} gaps; max {r['max_gap_seconds']:.1f}s (expected {r['expected_interval_seconds']:.1f}s)"
    )
lines += ["", "## Orderbook sampling gaps", ""]
for r in report["orderbook_sampling_gaps"][:100]:
    lines.append(
        f"- {r['venue']} {r['symbol']}: {r['gap_count']} gaps; max {r['max_gap_seconds']:.1f}s (declared {r['declared_interval_seconds']:.1f}s)"
    )
lines += [
    "",
    "## Other aggregated tables",
    "",
    f"- Candles: {report['other_aggregated_tables']['candles']['rows']:,}",
    f"- Candle evidence rows: {report['other_aggregated_tables']['candle_evidence']['rows']:,}",
    f"- Raw payload archive rows: {report['other_aggregated_tables']['raw_payload_archive']['rows']:,}",
    f"- Raw payload archive bytes: {report['other_aggregated_tables']['raw_payload_archive']['bytes']:,}",
    f"- Schema migration version: {report['other_aggregated_tables']['schema_migrations']['latest_version']}",
    "",
]
for r in report["other_aggregated_tables"]["candles"]["symbol_timeframes"][:200]:
    lines.append(
        f"- Candle {r['symbol']} {r['timeframe']}: {r['rows']:,} rows; {r['first_timestamp']} ? {r['last_timestamp']}"
    )
lines += ["", "## Special event kinds", ""]
for k, v in report["special_event_kinds"].items():
    lines.append(f"- {k}: {v:,}")
lines += ["", "## Quality issue codes", ""]
for r in report["quality_issue_codes"]:
    lines.append(f"- {r['code']} / {r['severity']}: {r['events']:,}")
lines += ["", "## Findings", ""]
if critical:
    lines.extend(f"- CRITICAL: {x}" for x in critical)
else:
    lines.append("- No critical lineage or receipt-integrity violations detected by these checks.")
lines += ["", "## Warnings", ""]
for x in report["assessment"].get("warnings", []):
    lines.append(f"- WARNING: {x}")
lines += ["", "## Timestamp violation breakdown", ""]
for r in report.get("timestamp_violation_breakdown", []):
    lines.append(
        f"- {r['venue']} / {r['market_type']} / {r['kind']} / {r['source']}: {r['events']} (observed>available={r['observed_after_available']}, available>received={r['available_after_received']}, received<observed={r['received_before_observed']})"
    )
lines += [
    "",
    "## Orderbook sequence classification",
    "",
    f"- Non-fallback sequence-invalid rows: {report.get('orderbook_sequence_invalid')}",
    f"- Unsequenced MEXC REST fallback snapshots: {report.get('orderbook_rest_fallback_unsequenced')}",
]
for r in report.get("orderbook_sequence_invalid_by_source", []):
    lines.append(f"- {r['venue']} / {r['source']}: {r['events']}")
lines += ["", "## PIT blockers", ""]
for x in report["assessment"]["pit_blockers"]:
    lines.append(f"- {x}")
lines += [
    "",
    "**Important:** PIT certification remains false and live trading remains unauthorized regardless of this audit result.",
    "",
]
md_path.write_text("\n".join(lines), encoding="utf-8")
print(
    json.dumps(
        {
            "status": report["assessment"]["status"],
            "events": report["totals"]["market_events"],
            "json_report": str(json_path),
            "markdown_report": str(md_path),
            "critical_findings": critical,
        },
        ensure_ascii=False,
    )
)
c.close()
