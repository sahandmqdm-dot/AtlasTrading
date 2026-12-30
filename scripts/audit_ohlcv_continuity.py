from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from atlas.api.app import _attach_market_data_partitions, _market_data_partition_paths

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "runtime"
PRIMARY = DATA / "atlas_market_data.sqlite3"
OUT = ROOT / "reports" / "market-data"
OUT.mkdir(parents=True, exist_ok=True)
STAMP = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def tf_ms(tf):
    m = re.fullmatch(r"(\d+)([mhdw])", tf or "")
    if not m:
        return None
    n, u = int(m.group(1)), m.group(2)
    return n * {"m": 60000, "h": 3600000, "d": 86400000, "w": 604800000}[u]


def parse_dt(v):
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        if d.tzinfo is None or d.utcoffset() is None:
            return None
        return d.astimezone(UTC)
    except (ValueError, TypeError):
        return None


def dec(v):
    try:
        x = Decimal(str(v))
        return x if x.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def signature(o, h, l, c, v, unit):
    return (str(o), str(h), str(l), str(c), str(v), unit)


def finish_series(groups):
    out = []
    for key, g in sorted(groups.items()):
        stamps = sorted(g["by_time"])
        expected = g["expected"]
        gaps = []
        missing = 0
        irregular = 0
        for a, b in zip(stamps, stamps[1:]):
            delta = b - a
            if delta > expected * 1.5:
                n = (delta // expected) - 1 if delta % expected == 0 else None
                if n is None:
                    irregular += 1
                else:
                    missing += n
                gaps.append({"from_ms": a, "to_ms": b, "delta_ms": delta, "missing_bars": n})
        span = ((stamps[-1] - stamps[0]) // expected + 1) if len(stamps) > 1 else len(stamps)
        duplicate_groups = [v for v in g["by_time"].values() if len(v) > 1]
        conflicts = sum(len({x["sig"] for x in v}) > 1 for v in duplicate_groups)
        out.append(
            {
                "series": list(key),
                "rows": g["rows"],
                "unique_bars": len(stamps),
                "first_open_time": datetime.fromtimestamp(stamps[0] / 1000, UTC).isoformat()
                if stamps
                else None,
                "last_open_time": datetime.fromtimestamp(stamps[-1] / 1000, UTC).isoformat()
                if stamps
                else None,
                "expected_bars_in_span": span,
                "coverage_pct": round(100 * len(stamps) / span, 4) if span else 100.0,
                "gap_count": len(gaps),
                "missing_bars_from_aligned_gaps": missing,
                "irregular_gap_count": irregular,
                "max_gap_seconds": max((x["delta_ms"] / 1000 for x in gaps), default=0),
                "duplicate_rows": sum(len(v) - 1 for v in duplicate_groups),
                "conflicting_duplicate_groups": conflicts,
                "invalid_ohlc_rows": g["invalid"],
                "missing_volume_rows": g["missing_volume"],
                "unknown_volume_unit_rows": g["unknown_volume"],
                "missing_lineage_rows": g["missing_lineage"],
                "missing_raw_payload_hash_rows": g["missing_hash"],
                "clock_status_missing_rows": g["clock_status_missing"],
                "clock_claimed_unverified_rows": g["clock_claimed_unverified"],
                "clock_claimed_synced_recently_rows": g["clock_claimed_synced_recently"],
                "clock_source_system_clock_rows": g["clock_source_system_clock"],
                "clock_evidence_missing_rows": g["clock_evidence_missing"],
                "clock_verified_rows": g["clock_verified"],
                "timestamp_order_violations": g["chronology"],
                "backfill_rows": g["backfill"],
                "open_time_alignment_errors": g["alignment"],
                "close_time_alignment_errors": g["close_alignment"],
                "open_candle_rows": g["open_candles"],
                "gaps": gaps[:100],
            }
        )
    return out


paths = _market_data_partition_paths(DATA, PRIMARY)
db = sqlite3.connect(PRIMARY.as_uri() + "?mode=ro", uri=True, timeout=60)
db.row_factory = sqlite3.Row
schemas = _attach_market_data_partitions(db, paths)
db.execute("BEGIN")
partition_meta = []
event_groups = {}
event_ids = {}
event_by_key = {}
source_identity_groups = defaultdict(set)
event_rows_total = 0
candle_rows_total = 0
for schema, path in zip(schemas, paths):
    tables = {
        x[0] for x in db.execute(f"SELECT name FROM {schema}.sqlite_master WHERE type='table'")
    }
    n = db.execute(f"SELECT COUNT(*) FROM {schema}.market_events").fetchone()[0]
    cn = db.execute(f"SELECT COUNT(*) FROM {schema}.market_events WHERE kind='CANDLE'").fetchone()[
        0
    ]
    legacy_count = (
        db.execute(f"SELECT COUNT(*) FROM {schema}.candles").fetchone()[0]
        if "candles" in tables
        else 0
    )
    archive_count = (
        db.execute(f"SELECT COUNT(*) FROM {schema}.raw_payload_archive").fetchone()[0]
        if "raw_payload_archive" in tables
        else 0
    )
    closure_rows = db.execute(
        f"SELECT COALESCE(json_type(payload_json,'$.is_closed'),'missing'),COUNT(*) FROM {schema}.market_events WHERE kind='CANDLE' AND json_valid(payload_json)=1 GROUP BY 1"
    ).fetchall()
    closure_counts = {k: v for k, v in closure_rows}
    partition_meta.append(
        {
            "schema": schema,
            "path": str(path),
            "bytes": path.stat().st_size,
            "market_events": n,
            "candle_events": cn,
            "legacy_candles": legacy_count,
            "candle_evidence": db.execute(
                f"SELECT COUNT(*) FROM {schema}.candle_evidence"
            ).fetchone()[0]
            if "candle_evidence" in tables
            else 0,
            "raw_payload_archive_rows": archive_count,
            "closed_true_rows": closure_counts.get("true", 0),
            "closed_false_rows": closure_counts.get("false", 0),
            "closed_unknown_rows": closure_counts.get("missing", 0),
        }
    )
    sql = f"""SELECT event_id,venue,market_type,symbol,exchange_ts_ms,received_at,available_at,observed_at,source,raw_payload_hash,payload_json,is_backfill FROM {schema}.market_events WHERE kind='CANDLE' AND json_valid(payload_json)=1"""
    for row in db.execute(sql):
        x = dict(row)
        event_rows_total += 1
        try:
            p = json.loads(x["payload_json"])
        except Exception:
            continue
        tf = p.get("interval")
        op = p.get("open_time_ms")
        cl = p.get("close_time_ms")
        if not tf or op is None:
            continue
        meta = (
            p.get("_timestamp_metadata") if isinstance(p.get("_timestamp_metadata"), dict) else {}
        )
        clock_status = meta.get("clock_sync_status")
        clock_source = meta.get("clock_source")
        clock_evidence_id = meta.get("clock_authority_evidence_id") or meta.get("clock_evidence_id")
        clock_policy_status = meta.get("clock_policy_status")
        clock_verified = (
            bool(clock_evidence_id)
            and clock_status == "SYNCED"
            and clock_policy_status == "PASS_FOR_LOCAL_TIMESTAMPING"
            and str(clock_source or "").lower()
            not in {"system_clock", "local cmos clock", "unknown", ""}
        )
        try:
            op = int(op)
            cl = int(cl) if cl is not None else None
        except (TypeError, ValueError):
            continue
        expected = tf_ms(tf)
        if not expected:
            continue
        unit = (
            "BASE_ASSET"
            if p.get("volume_base") is not None
            else "CONTRACTS"
            if p.get("volume_contracts") is not None
            else "UNKNOWN"
        )
        vol = (
            p.get("volume_base") if p.get("volume_base") is not None else p.get("volume_contracts")
        )
        vals = [dec(p.get(k)) for k in ("open", "high", "low", "close")]
        v = dec(vol)
        invalid = any(z is None for z in vals) or v is None
        if not invalid:
            o, h, l, c = vals
            invalid = min(o, h, l, c) <= 0 or v < 0 or h < max(o, c, l) or l > min(o, c, h)
        ob, av, rec = (parse_dt(x.get(k)) for k in ("observed_at", "available_at", "received_at"))
        chronology = 0 if ob and av and rec and ob <= av <= rec else 1
        missing_lineage = not all(
            x.get(k)
            for k in (
                "event_id",
                "source",
                "observed_at",
                "available_at",
                "received_at",
                "exchange_ts_ms",
            )
        )
        key = (x["venue"], x["market_type"], x["symbol"], tf)
        if key not in event_groups:
            event_groups[key] = {
                "expected": expected,
                "rows": 0,
                "by_time": defaultdict(list),
                "invalid": 0,
                "missing_volume": 0,
                "unknown_volume": 0,
                "missing_lineage": 0,
                "missing_hash": 0,
                "clock_status_missing": 0,
                "clock_claimed_unverified": 0,
                "clock_claimed_synced_recently": 0,
                "clock_source_system_clock": 0,
                "clock_evidence_missing": 0,
                "clock_verified": 0,
                "chronology": 0,
                "backfill": 0,
                "alignment": 0,
                "close_alignment": 0,
                "open_candles": 0,
            }
        g = event_groups[key]
        g["rows"] += 1
        g["invalid"] += int(invalid)
        g["missing_volume"] += int(vol is None)
        g["unknown_volume"] += int(unit == "UNKNOWN")
        g["missing_lineage"] += int(missing_lineage)
        g["missing_hash"] += int(not x.get("raw_payload_hash"))
        g["clock_status_missing"] += int(not clock_status)
        g["clock_claimed_unverified"] += int(clock_status == "UNVERIFIED")
        g["clock_claimed_synced_recently"] += int(clock_status == "SYNCED_RECENTLY")
        g["clock_source_system_clock"] += int(str(clock_source or "").lower() == "system_clock")
        g["clock_evidence_missing"] += int(not clock_evidence_id)
        g["clock_verified"] += int(clock_verified)
        g["chronology"] += chronology
        g["backfill"] += int(bool(x.get("is_backfill")))
        g["alignment"] += int(op % expected != 0)
        g["close_alignment"] += int(cl is not None and cl != op + expected - 1)
        g["open_candles"] += int(p.get("is_closed") is False)
        sig = signature(*(p.get(k) for k in ("open", "high", "low", "close")), vol, unit)
        g["by_time"][op].append({"sig": sig, "event_id": x["event_id"], "partition": schema})
        evkey = (x["symbol"], tf, x["venue"], op)
        event_by_key.setdefault(evkey, set()).add(sig)
        source_identity_groups[
            (x["venue"], x["market_type"], x["symbol"], tf, op, x.get("source"))
        ].add(sig)
        if x["event_id"]:
            item = (
                schema,
                x.get("raw_payload_hash"),
                hashlib.sha256(x["payload_json"].encode()).hexdigest(),
                evkey,
            )
            event_ids.setdefault(x["event_id"], []).append(item)

# Cross-partition and event-id duplicate audit.
dup_id_groups = []
dup_id_conflicts = 0
dup_id_rows = 0
source_conflicts = Counter()
for key, signatures in source_identity_groups.items():
    if len(signatures) > 1:
        source_conflicts[(key[0], key[-1])] += 1
for eid, items in event_ids.items():
    if len(items) > 1:
        dup_id_rows += len(items) - 1
        conflict = len({(i[1], i[2]) for i in items}) > 1
        dup_id_conflicts += int(conflict)
        dup_id_groups.append(
            {"event_id": eid, "partitions": [i[0] for i in items], "conflict": conflict}
        )

event_series = finish_series(event_groups)
# Legacy candles and evidence (the manifest currently has no legacy rows in archive, but iterate every partition).
legacy_groups = {}
legacy_rows_total = 0
legacy_event_overlap = 0
legacy_event_conflicts = 0
legacy_missing_evidence = 0
for schema, path in zip(schemas, paths):
    tables = {
        x[0] for x in db.execute(f"SELECT name FROM {schema}.sqlite_master WHERE type='table'")
    }
    if "candles" not in tables:
        continue
    if db.execute(f"SELECT COUNT(*) FROM {schema}.candles").fetchone()[0] == 0:
        continue
    has_ev = "candle_evidence" in tables
    cols = "c.timestamp,c.symbol,c.timeframe,c.source,c.open,c.high,c.low,c.close,c.volume,c.volume_unit"
    if has_ev:
        cols += ",e.evidence_status,e.source_event_id,e.observed_at,e.available_at,e.received_at,e.raw_payload_hash"
    else:
        cols += ",NULL AS evidence_status,NULL AS source_event_id,NULL AS observed_at,NULL AS available_at,NULL AS received_at,NULL AS raw_payload_hash"
    join = (
        f"LEFT JOIN {schema}.candle_evidence e USING(symbol,timeframe,timestamp)" if has_ev else ""
    )
    for row in db.execute(f"SELECT {cols} FROM {schema}.candles c {join}"):
        x = dict(row)
        legacy_rows_total += 1
        dt = parse_dt(x["timestamp"])
        expected = tf_ms(x["timeframe"])
        if not dt or not expected:
            continue
        ms = int(dt.timestamp() * 1000)
        unit = x.get("volume_unit") or "UNKNOWN"
        vals = [dec(x.get(k)) for k in ("open", "high", "low", "close", "volume")]
        invalid = any(z is None for z in vals)
        if not invalid:
            o, h, l, c, v = vals
            invalid = min(o, h, l, c) <= 0 or v < 0 or h < max(o, c, l) or l > min(o, c, h)
        key = (x["symbol"], x["timeframe"], x["source"])
        if key not in legacy_groups:
            legacy_groups[key] = {
                "expected": expected,
                "rows": 0,
                "by_time": defaultdict(list),
                "invalid": 0,
                "missing_volume": 0,
                "unknown_volume": 0,
                "missing_lineage": 0,
                "missing_hash": 0,
                "clock_status_missing": 0,
                "clock_claimed_unverified": 0,
                "clock_claimed_synced_recently": 0,
                "clock_source_system_clock": 0,
                "clock_evidence_missing": 0,
                "clock_verified": 0,
                "chronology": 0,
                "backfill": 0,
                "alignment": 0,
                "close_alignment": 0,
                "open_candles": 0,
                "pit_ineligible": 0,
            }
        g = legacy_groups[key]
        g["rows"] += 1
        g["invalid"] += int(invalid)
        g["missing_volume"] += int(x.get("volume") is None)
        g["unknown_volume"] += int(unit == "UNKNOWN")
        g["missing_lineage"] += int(
            not all(
                x.get(k) for k in ("source_event_id", "observed_at", "available_at", "received_at")
            )
        )
        g["missing_hash"] += int(not x.get("raw_payload_hash"))
        g["clock_status_missing"] += 1
        g["clock_evidence_missing"] += 1
        g["chronology"] += int(
            not (
                parse_dt(x.get("observed_at"))
                and parse_dt(x.get("available_at"))
                and parse_dt(x.get("received_at"))
                and parse_dt(x["observed_at"])
                <= parse_dt(x["available_at"])
                <= parse_dt(x["received_at"])
            )
        )
        g["pit_ineligible"] += int(x.get("evidence_status") != "CERTIFIED")
        sig = signature(
            *(x.get(k) for k in ("open", "high", "low", "close")), x.get("volume"), unit
        )
        g["by_time"][ms].append({"sig": sig, "partition": schema})
        venue = x["source"].lower().split(".")[0]
        matches = event_by_key.get((x["symbol"], x["timeframe"], venue, ms), set())
        if matches:
            legacy_event_overlap += 1
            if sig not in matches:
                legacy_event_conflicts += 1
legacy_series = finish_series(legacy_groups)
# Legacy per-series PIT status and cross-store overlap summary.
for item in legacy_series:
    key = tuple(item["series"])
    item["pit_ineligible_rows"] = legacy_groups[key]["pit_ineligible"]

db.close()
summary = {
    "partition_count": len(partition_meta),
    "market_events_total": sum(x["market_events"] for x in partition_meta),
    "candle_event_rows": event_rows_total,
    "unique_candle_event_ids": len(event_ids),
    "duplicate_event_id_groups": len(dup_id_groups),
    "duplicate_event_id_extra_rows": dup_id_rows,
    "duplicate_event_id_conflicting_groups": dup_id_conflicts,
    "event_series": len(event_series),
    "event_gap_count": sum(x["gap_count"] for x in event_series),
    "event_missing_bars": sum(x["missing_bars_from_aligned_gaps"] for x in event_series),
    "event_conflicting_duplicate_groups": sum(
        x["conflicting_duplicate_groups"] for x in event_series
    ),
    "event_duplicate_rows": sum(x["duplicate_rows"] for x in event_series),
    "event_conflict_groups_by_source": [
        {"venue": k[0], "source": k[1], "groups": v} for k, v in source_conflicts.most_common()
    ],
    "raw_payload_archive_rows": sum(x["raw_payload_archive_rows"] for x in partition_meta),
    "event_closed_true_rows": sum(x["closed_true_rows"] for x in partition_meta),
    "event_closed_false_rows": sum(x["closed_false_rows"] for x in partition_meta),
    "event_closed_unknown_rows": sum(x["closed_unknown_rows"] for x in partition_meta),
    "event_invalid_ohlc_rows": sum(x["invalid_ohlc_rows"] for x in event_series),
    "event_missing_lineage_rows": sum(x["missing_lineage_rows"] for x in event_series),
    "event_missing_raw_payload_hash_rows": sum(
        x["missing_raw_payload_hash_rows"] for x in event_series
    ),
    "event_clock_status_missing_rows": sum(x["clock_status_missing_rows"] for x in event_series),
    "event_clock_claimed_unverified_rows": sum(
        x["clock_claimed_unverified_rows"] for x in event_series
    ),
    "event_clock_claimed_synced_recently_rows": sum(
        x["clock_claimed_synced_recently_rows"] for x in event_series
    ),
    "event_clock_source_system_clock_rows": sum(
        x["clock_source_system_clock_rows"] for x in event_series
    ),
    "event_clock_evidence_missing_rows": sum(
        x["clock_evidence_missing_rows"] for x in event_series
    ),
    "event_clock_verified_rows": sum(x["clock_verified_rows"] for x in event_series),
    "event_timestamp_order_violations": sum(x["timestamp_order_violations"] for x in event_series),
    "event_unknown_volume_unit_rows": sum(x["unknown_volume_unit_rows"] for x in event_series),
    "event_backfill_rows": sum(x["backfill_rows"] for x in event_series),
    "event_open_candle_rows": sum(x["open_candle_rows"] for x in event_series),
    "legacy_candle_rows": legacy_rows_total,
    "legacy_series": len(legacy_series),
    "legacy_gap_count": sum(x["gap_count"] for x in legacy_series),
    "legacy_missing_bars": sum(x["missing_bars_from_aligned_gaps"] for x in legacy_series),
    "legacy_invalid_ohlc_rows": sum(x["invalid_ohlc_rows"] for x in legacy_series),
    "legacy_pit_ineligible_rows": sum(x["pit_ineligible_rows"] for x in legacy_series),
    "legacy_event_overlap_rows": legacy_event_overlap,
    "legacy_event_conflicting_overlap_rows": legacy_event_conflicts,
    "pit_certified": False,
    "risk_authorized": False,
    "execution_authorized": False,
}
status = (
    "CONTINUITY_CLEAN"
    if not any(
        (
            summary["event_gap_count"],
            summary["event_conflicting_duplicate_groups"],
            summary["event_invalid_ohlc_rows"],
            summary["event_missing_lineage_rows"],
            summary["event_missing_raw_payload_hash_rows"],
            summary["event_clock_status_missing_rows"],
            summary["event_clock_claimed_unverified_rows"],
            summary["event_clock_evidence_missing_rows"],
            summary["event_timestamp_order_violations"],
            summary["event_unknown_volume_unit_rows"],
            summary["duplicate_event_id_conflicting_groups"],
            summary["legacy_gap_count"],
            summary["legacy_invalid_ohlc_rows"],
            summary["legacy_event_conflicting_overlap_rows"],
        )
    )
    else "CONTINUITY_GAPS_OR_DATA_QUALITY_ISSUES"
)
report = {
    "generated_at_utc": datetime.now(UTC).isoformat(),
    "database_mode": "READ_ONLY_LOGICAL_PARTITION_AGGREGATION",
    "manifest": str(DATA / "atlas_market_data_partition_manifest.json"),
    "partitions": partition_meta,
    "summary": summary,
    "assessment": {
        "status": status,
        "pit_status": "NOT_CERTIFIED",
        "trading_status": "DISABLED_PAPER_ONLY",
    },
    "event_series": event_series,
    "legacy_series": legacy_series,
    "duplicate_event_id_groups_sample": dup_id_groups[:100],
}
jp = OUT / f"OHLCV_PARTITION_CONTINUITY_AUDIT_{STAMP}.json"
mp = OUT / f"OHLCV_PARTITION_CONTINUITY_AUDIT_{STAMP}.md"
jp.write_text(
    json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
)
lines = [
    "# Atlas OHLCV Partition Continuity Audit",
    "",
    f"Generated UTC: {report['generated_at_utc']}",
    f"Status: **{status}**",
    "",
    f"- Partitions: {len(partition_meta)}",
    f"- Market events: {summary['market_events_total']:,}",
    f"- Candle event rows: {event_rows_total:,}",
    f"- Unique candle event IDs: {summary['unique_candle_event_ids']:,}",
    f"- Duplicate event-ID groups: {summary['duplicate_event_id_groups']:,} (conflicts {summary['duplicate_event_id_conflicting_groups']:,})",
    f"- Event series: {len(event_series)}; gaps {summary['event_gap_count']:,}; missing bars {summary['event_missing_bars']:,}",
    f"- Event invalid OHLC: {summary['event_invalid_ohlc_rows']:,}; missing lineage {summary['event_missing_lineage_rows']:,}; missing raw hash {summary['event_missing_raw_payload_hash_rows']:,}",
    f"- Clock evidence: verified {summary['event_clock_verified_rows']:,}; missing evidence {summary['event_clock_evidence_missing_rows']:,}; missing status {summary['event_clock_status_missing_rows']:,}; claimed SYNCED_RECENTLY {summary['event_clock_claimed_synced_recently_rows']:,}; system_clock source {summary['event_clock_source_system_clock_rows']:,}",
    f"- Conflicting identities by source: {summary['event_conflict_groups_by_source']}",
    f"- Raw payload archive rows: {summary['raw_payload_archive_rows']:,}; closure true/false/unknown: {summary['event_closed_true_rows']:,}/{summary['event_closed_false_rows']:,}/{summary['event_closed_unknown_rows']:,}",
    f"- Event timestamp-order violations: {summary['event_timestamp_order_violations']:,}; unknown volume units {summary['event_unknown_volume_unit_rows']:,}",
    f"- Legacy candle rows: {legacy_rows_total:,}; series {len(legacy_series)}; gaps {summary['legacy_gap_count']:,}; PIT-ineligible {summary['legacy_pit_ineligible_rows']:,}",
    f"- Legacy/event overlapping bars: {legacy_event_overlap:,}; conflicting overlaps {legacy_event_conflicts:,}",
    "",
    "## Partitions",
    "",
]
for p in partition_meta:
    lines.append(
        f"- {p['schema']}: {p['path']} — {p['market_events']:,} events, {p['candle_events']:,} candles, {p['legacy_candles']:,} legacy rows, raw archive {p['raw_payload_archive_rows']:,}"
    )
lines += ["", "## Event series", ""]
for x in event_series:
    lines.append(
        f"- {'/'.join(x['series'])}: {x['rows']:,} rows; coverage {x['coverage_pct']}%; gaps {x['gap_count']}; missing {x['missing_bars_from_aligned_gaps']}; duplicates {x['duplicate_rows']}; conflicts {x['conflicting_duplicate_groups']}; invalid {x['invalid_ohlc_rows']}; lineage missing {x['missing_lineage_rows']}"
    )
lines += ["", "## Legacy series", ""]
for x in legacy_series:
    lines.append(
        f"- {'/'.join(x['series'])}: {x['rows']:,} rows; coverage {x['coverage_pct']}%; gaps {x['gap_count']}; PIT-ineligible {x['pit_ineligible_rows']}"
    )
lines += [
    "",
    "**Safety:** diagnostic/read-only report. No database rows, PIT data, collectors, or trading settings were modified. PIT remains NOT_CERTIFIED; risk and execution remain disabled.",
    "",
]
mp.write_text("\n".join(lines), encoding="utf-8")
print(
    json.dumps(
        {"status": status, "summary": summary, "json": str(jp), "markdown": str(mp)},
        ensure_ascii=False,
    ),
    flush=True,
)
