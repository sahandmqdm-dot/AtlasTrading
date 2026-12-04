"""Read-only, source-isolated Futures cost-evidence coverage manifests.

This module audits stored evidence. It does not estimate fills, synthesize quotes,
authorize a strategy, mutate the ledger, or enable execution.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Iterable

SCHEMA_VERSION = "atlas-cost-evidence-coverage-v3"
FUTURES_SCOPE = "FUTURES_LINEAR_USDT_PERPETUAL"


def _aware(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value.astimezone(UTC)


def _stamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return _aware(parsed, "database timestamp")


def _timeframe_seconds(value: str) -> int:
    match = re.fullmatch(r"(\d+)([mhd])", str(value).strip().lower())
    if not match:
        raise ValueError("timeframe must use m, h, or d units")
    amount = int(match.group(1))
    if amount < 1:
        raise ValueError("timeframe interval must be positive")
    return amount * {"m": 60, "h": 3600, "d": 86400}[match.group(2)]


def _digest(payload: object) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1)]


def _coverage(rows: list[dict], *, expected_interval_seconds: float,
              max_gap_seconds: float) -> dict:
    """Measure the latest uninterrupted segment inside a bounded recent scan window.

    Bounding the scan avoids full-history joins against multi-million-row L2 depth
    tables. A gap inside this scan remains visible; older history is intentionally
    outside this coverage report and is not deleted or modified.
    """
    stamps = [_stamp(row["exchange_ts"]) for row in rows]
    gaps = [(b - a).total_seconds() for a, b in zip(stamps, stamps[1:])]
    break_offsets = [index + 1 for index, gap in enumerate(gaps)
                     if gap > max_gap_seconds]
    segment_start = break_offsets[-1] if break_offsets else 0
    eligible_stamps = stamps[segment_start:]
    eligible_gaps = [(b - a).total_seconds()
                     for a, b in zip(eligible_stamps, eligible_stamps[1:])]

    def duration(values: list[datetime]) -> float:
        return max(0.0, (values[-1] - values[0]).total_seconds()) if len(values) > 1 else 0.0

    archive_duration = duration(stamps)
    eligible_duration = duration(eligible_stamps)
    expected = eligible_duration / expected_interval_seconds + 1 if eligible_stamps else 0.0
    density = min(1.0, len(eligible_stamps) / expected) if expected else 0.0
    archive_duplicates = len(stamps) - len(set(stamps))
    eligible_duplicates = len(eligible_stamps) - len(set(eligible_stamps))
    return {
        # Primary fields describe only the currently eligible uninterrupted segment.
        "snapshot_count": len(eligible_stamps),
        "first_timestamp": eligible_stamps[0].isoformat() if eligible_stamps else None,
        "last_timestamp": eligible_stamps[-1].isoformat() if eligible_stamps else None,
        "duration_hours": round(eligible_duration / 3600, 4),
        "expected_interval_seconds": expected_interval_seconds,
        "expected_observations": round(expected, 2),
        "observation_density": round(density, 4),
        "median_gap_seconds": round(median(eligible_gaps), 3) if eligible_gaps else None,
        "p95_gap_seconds": round(_p95(eligible_gaps), 3) if eligible_gaps else None,
        "max_gap_seconds": round(max(eligible_gaps), 3) if eligible_gaps else None,
        "duplicate_timestamps": eligible_duplicates,
        # Full archive diagnostics remain visible and are included in the fingerprint.
        "archive_snapshot_count": len(stamps),
        "archive_first_timestamp": stamps[0].isoformat() if stamps else None,
        "archive_last_timestamp": stamps[-1].isoformat() if stamps else None,
        "archive_duration_hours": round(archive_duration / 3600, 4),
        "archive_max_gap_seconds": round(max(gaps), 3) if gaps else None,
        "historical_gap_count": len(break_offsets),
        "archive_duplicate_timestamps": archive_duplicates,
    }


def _read_symbol(db: sqlite3.Connection, symbol: str, *, venue_id: str, candle_source: str,
                 funding_source: str, l2_source: str, mark_source: str, timeframe: str,
                 expected_interval_seconds: float, now: datetime,
                 min_l2_hours: float, min_density: float, max_gap_seconds: float,
                 stale_after_seconds: float, minimum_depth_levels: int,
                 depth_sample_interval_seconds: int, mark_interval_seconds: float,
                 min_mark_density: float, funding_interval_hours: float,
                 min_funding_coverage: float) -> dict:
    reasons: list[str] = []
    l2_rows = db.execute(
        """SELECT m.exchange_ts,m.receive_ts,m.processing_ts,m.sequence_quality,
                  m.exchange_age_seconds,m.market_scope,m.execution_authorized,
                  CAST(b.best_bid AS REAL) AS best_bid,
                  CAST(b.best_ask AS REAL) AS best_ask,
                  CAST(b.bid_size AS REAL) AS bid_size,
                  CAST(b.ask_size AS REAL) AS ask_size
           FROM futures_l2_snapshot_metadata m
           LEFT JOIN order_book_snapshots b
             ON b.symbol=m.symbol AND b.timestamp=m.exchange_ts AND b.source=m.source
           WHERE m.symbol=? AND m.source=? AND m.market_scope=? AND m.exchange_ts>=?
           ORDER BY m.exchange_ts""",
        (symbol, l2_source, FUTURES_SCOPE,
         (now - timedelta(hours=min_l2_hours + 2.0)).isoformat()),
    ).fetchall()
    rows = []
    for row in l2_rows:
        (exchange_ts, receive_ts, processing_ts, sequence_quality, exchange_age,
         market_scope, authorized, bid, ask, bid_size, ask_size) = row
        if int(authorized) != 1:
            continue
        valid_book = (
            bid is not None and ask is not None and bid_size is not None and ask_size is not None
            and all(math.isfinite(float(x)) and float(x) > 0 for x in (bid, ask, bid_size, ask_size))
            and float(ask) > float(bid)
        )
        try:
            age = float(exchange_age)
        except (TypeError, ValueError, OverflowError):
            continue
        if sequence_quality != "SEQUENCE_CONTIGUOUS" or not valid_book or not math.isfinite(age) or abs(age) > 10:
            continue
        rows.append({
            "exchange_ts": exchange_ts, "receive_ts": receive_ts,
            "processing_ts": processing_ts, "sequence_quality": sequence_quality,
            "exchange_age_seconds": age, "market_scope": market_scope,
            "execution_authorized": int(authorized), "best_bid": float(bid),
            "best_ask": float(ask), "bid_size": float(bid_size), "ask_size": float(ask_size),
        })

    # Verify full-depth shape at deterministic one-minute samples plus the latest
    # snapshot. This is a coverage sample, not a claim that every stored ladder was
    # exhaustively re-read; trade-level replay still validates the exact fill book.
    sampled_timestamps = []
    seen_buckets = set()
    for item in rows:
        bucket = int(_stamp(item["exchange_ts"]).timestamp()) // depth_sample_interval_seconds
        if bucket not in seen_buckets:
            sampled_timestamps.append(item["exchange_ts"])
            seen_buckets.add(bucket)
    if rows and (not sampled_timestamps or sampled_timestamps[-1] != rows[-1]["exchange_ts"]):
        sampled_timestamps.append(rows[-1]["exchange_ts"])
    depth_sample_rows = []
    depth_by_snapshot = {}
    for offset in range(0, len(sampled_timestamps), 400):
        batch = sampled_timestamps[offset:offset + 400]
        placeholders = ",".join("?" for _ in batch)
        query = f"""SELECT timestamp,side,COUNT(*),MIN(level),MAX(level),
                    SUM(CASE WHEN CAST(price AS REAL)>0 AND CAST(quantity AS REAL)>0 THEN 1 ELSE 0 END)
                    FROM order_book_levels WHERE symbol=? AND source=?
                    AND timestamp IN ({placeholders}) GROUP BY timestamp,side"""
        depth_sample_rows.extend(db.execute(query, (symbol, l2_source, *batch)).fetchall())
    for timestamp, side, count, min_level, max_level, valid_count in depth_sample_rows:
        depth_by_snapshot.setdefault(timestamp, {})[side] = {
            "count": int(count), "min_level": min_level, "max_level": max_level,
            "valid_count": int(valid_count or 0),
        }
    depth_valid_samples = 0
    for timestamp in sampled_timestamps:
        sides = depth_by_snapshot.get(timestamp, {})
        good = all(
            side in sides and sides[side]["count"] >= minimum_depth_levels
            and sides[side]["valid_count"] >= minimum_depth_levels
            and sides[side]["min_level"] == 0
            and sides[side]["max_level"] >= minimum_depth_levels - 1
            for side in ("bid", "ask")
        )
        depth_valid_samples += int(good)
    if not sampled_timestamps:
        reasons.append("NO_DEPTH_SAMPLES_AVAILABLE")
    elif depth_valid_samples != len(sampled_timestamps):
        reasons.append("INCOMPLETE_DEPTH_IN_L2_SAMPLE")
    if len(rows) != len(l2_rows):
        reasons.append("REJECTED_OR_UNAUTHORIZED_L2_SNAPSHOTS")
    coverage = _coverage(rows, expected_interval_seconds=expected_interval_seconds,
                         max_gap_seconds=max_gap_seconds)
    eligible_start = _stamp(coverage["first_timestamp"]) if coverage["first_timestamp"] else None
    eligible_rows = [row for row in rows if eligible_start and _stamp(row["exchange_ts"]) >= eligible_start]
    if not rows:
        reasons.append("NO_AUTHORIZED_CONTIGUOUS_FUTURES_L2")
        window_start = window_end = None
    else:
        window_start = eligible_start
        window_end = _stamp(eligible_rows[-1]["exchange_ts"]) if eligible_rows else None
    if coverage["duration_hours"] < min_l2_hours:
        reasons.append("INSUFFICIENT_FORWARD_L2_DURATION")
    if coverage["observation_density"] < min_density:
        reasons.append("LOW_L2_OBSERVATION_DENSITY")
    if (coverage["max_gap_seconds"] or 0) > max_gap_seconds:
        reasons.append("EXCESSIVE_L2_COLLECTION_GAP")
    if coverage["duplicate_timestamps"]:
        reasons.append("DUPLICATE_L2_TIMESTAMPS")
    last = _stamp(rows[-1]["exchange_ts"]) if rows else None
    age = max(0.0, (now - last).total_seconds()) if last else None
    if age is None or age > stale_after_seconds:
        reasons.append("L2_CAPTURE_STALE")

    candle_rows = []
    if window_start and window_end:
        has_conflict_table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='candle_conflicts'"
        ).fetchone() is not None
        conflict_filter = (
            " AND NOT EXISTS (SELECT 1 FROM candle_conflicts q "
            "WHERE q.symbol=candles.symbol AND q.timeframe=candles.timeframe "
            "AND q.timestamp=candles.timestamp AND q.source=candles.source)"
            if has_conflict_table else ""
        )
        candle_rows = db.execute(
            """SELECT timestamp,open,high,low,close,volume,source FROM candles
               WHERE symbol=? AND timeframe=? AND source=? AND timestamp>=? AND timestamp<=?""" +
            conflict_filter + " ORDER BY timestamp",
            (symbol, timeframe, candle_source, window_start.isoformat(), window_end.isoformat()),
        ).fetchall()
    candle_stamps = [_stamp(row[0]) for row in candle_rows]
    candle_interval = _timeframe_seconds(timeframe)
    candle_gaps = [
        max(0, round((b - a).total_seconds() / candle_interval) - 1)
        for a, b in zip(candle_stamps, candle_stamps[1:])
    ]
    if not candle_rows:
        reasons.append("NO_MATCHING_VENUE_OHLCV_IN_L2_WINDOW")
    if any(gap > 0 for gap in candle_gaps):
        reasons.append("OHLCV_GAPS_IN_CAPTURE_WINDOW")
    if any(int(stamp.timestamp()) % candle_interval for stamp in candle_stamps):
        reasons.append("MISALIGNED_OHLCV_TIMESTAMPS")

    mark_rows = []
    if window_start and window_end:
        raw_marks = db.execute(
            """SELECT exchange_ts,receive_ts,quality_status,payload_json
               FROM futures_market_observations
               WHERE symbol=? AND provider=? AND market_type='linear_perpetual'
                 AND event_type='mark' AND exchange_ts>=? AND exchange_ts<=?
               ORDER BY exchange_ts""",
            (symbol, mark_source, window_start.isoformat(), window_end.isoformat()),
        ).fetchall()
        for mark in raw_marks:
            try:
                payload = json.loads(mark[3])
                price = float(payload.get("mark_price"))
                exchange_time = _stamp(mark[0])
                receive_time = _stamp(mark[1])
                age_seconds = (now - exchange_time).total_seconds()
            except (TypeError, ValueError, json.JSONDecodeError, OverflowError):
                continue
            if (mark[2] == "FRESH" and math.isfinite(price) and price > 0
                    and abs((receive_time - exchange_time).total_seconds()) <= 10):
                mark_rows.append({"exchange_ts": mark[0], "receive_ts": mark[1],
                                  "quality_status": mark[2], "mark_price": price})
    if not mark_rows:
        reasons.append("NO_FRESH_SAME_VENUE_MARK_PRICE_IN_L2_WINDOW")
    mark_expected = (window_end - window_start).total_seconds() / mark_interval_seconds + 1 if window_start and window_end else 0
    mark_density = min(1.0, len(mark_rows) / mark_expected) if mark_expected > 0 else 0.0
    if mark_expected > 0 and mark_density < min_mark_density:
        reasons.append("LOW_MARK_PRICE_OBSERVATION_DENSITY")
    mark_age = max(0.0, (now - _stamp(mark_rows[-1]["exchange_ts"])).total_seconds()) if mark_rows else None
    if mark_age is None or mark_age > stale_after_seconds:
        reasons.append("MARK_PRICE_STALE")

    funding_rows = db.execute(
        """SELECT timestamp,funding_rate,source,receive_ts FROM funding_settlements
           WHERE symbol=? AND source=? ORDER BY timestamp""",
        (symbol, funding_source),
    ).fetchall()
    if not funding_rows:
        reasons.append("NO_REALIZED_FUNDING_HISTORY_FOR_SOURCE")
    funding_in_window = []
    if window_start and window_end:
        funding_in_window = [
            row for row in funding_rows
            if window_start <= _stamp(row[0]) <= window_end
        ]

    window_hours = ((window_end - window_start).total_seconds() / 3600
                    if window_start and window_end else 0.0)
    expected_funding = window_hours / funding_interval_hours
    funding_coverage = (min(1.0, len(funding_in_window) / expected_funding)
                        if expected_funding > 0 else 0.0)
    if expected_funding > 0 and funding_coverage < min_funding_coverage:
        reasons.append("INSUFFICIENT_REALIZED_FUNDING_SETTLEMENT_COVERAGE")

    raw_evidence = {
        "symbol": symbol, "venue_id": venue_id,
        "sources": {"ohlcv": candle_source, "funding": funding_source,
                    "l2": l2_source, "mark": mark_source},
        "timeframe": timeframe, "l2_rows": l2_rows, "validated_l2_rows": rows,
        "depth_sample_rows": depth_sample_rows, "mark_rows": mark_rows,
        "eligible_contiguous_l2_rows": eligible_rows,
        "ohlcv_rows": candle_rows, "funding_rows": funding_rows,
    }
    fingerprint = _digest(raw_evidence)
    fee_slippage_reasons = ["FEE_TIER_NOT_VERIFIED", "SLIPPAGE_MODEL_NOT_CALIBRATED"]
    reasons.extend(fee_slippage_reasons)
    return {
        "symbol": symbol, "venue_id": None, "sources": raw_evidence["sources"],
        "scan_window_start": (now - timedelta(hours=min_l2_hours + 2.0)).isoformat(),
        "capture_window": {
            "start": window_start.isoformat() if window_start else None,
            "end": window_end.isoformat() if window_end else None,
        },
        "l2_coverage": {**coverage, "latest_age_seconds": round(age, 3) if age is not None else None,
                        "source": l2_source, "authorized_futures_scope": FUTURES_SCOPE,
                        "required_depth_levels_per_side": minimum_depth_levels,
                        "depth_sample_interval_seconds": depth_sample_interval_seconds,
                        "depth_sample_count": len(sampled_timestamps),
                        "depth_valid_sample_count": depth_valid_samples,
                        "depth_sample_verified": bool(sampled_timestamps)
                            and depth_valid_samples == len(sampled_timestamps)},
        "mark_price": {
            "source": mark_source, "valid_observation_count": len(mark_rows),
            "expected_observations": round(mark_expected, 2),
            "observation_density": round(mark_density, 4),
            "latest_age_seconds": round(mark_age, 3) if mark_age is not None else None,
            "latest_timestamp": mark_rows[-1]["exchange_ts"] if mark_rows else None,
            "same_venue": mark_source == venue_id,
        },
        "ohlcv": {
            "source": candle_source, "timeframe": timeframe, "count": len(candle_rows),
            "first_timestamp": candle_stamps[0].isoformat() if candle_stamps else None,
            "last_timestamp": candle_stamps[-1].isoformat() if candle_stamps else None,
            "gap_count": sum(candle_gaps),
        },
        "funding": {
            "source": funding_source, "realized_settlement_count": len(funding_rows),
            "settlements_in_l2_window": len(funding_in_window),
            "expected_settlements_in_l2_window": round(expected_funding, 3),
            "window_coverage_ratio": round(funding_coverage, 4),
            "minimum_window_coverage_ratio": min_funding_coverage,
            "settlement_interval_hours": funding_interval_hours,
            "first_timestamp": funding_rows[0][0] if funding_rows else None,
            "last_timestamp": funding_rows[-1][0] if funding_rows else None,
            "model": "realized_exchange_settlements",
            "note": "Funding is charged only when a replayed position actually overlaps a settlement timestamp.",
        },
        "cost_models": {"fee": "UNVERIFIED_VENUE_TIER", "slippage": "NOT_CALIBRATED",
                        "spread": "TIMESTAMPED_L2_TOP_OF_BOOK_ONLY"},
        "data_fingerprint": fingerprint,
        "eligible_for_costed_oos": False,
        "edge_gate_compatible": False,
        "reasons": sorted(set(reasons)),
    }


def build_cost_evidence_manifest(database_path: str | Path, symbols: Iterable[str], *,
                                  venue_id: str, candle_source: str,
                                  funding_source: str, l2_source: str, mark_source: str,
                                  timeframe: str = "15m", now: datetime | None = None,
                                  min_l2_hours: float = 168.0,
                                  expected_interval_seconds: float = 5.0,
                                  min_density: float = 0.80,
                                  max_gap_seconds: float = 30.0,
                                  stale_after_seconds: float = 120.0,
                                  minimum_depth_levels: int = 10,
                                  depth_sample_interval_seconds: int = 60,
                                  mark_interval_seconds: float = 180.0,
                                  min_mark_density: float = 0.80,
                                  funding_interval_hours: float = 8.0,
                                  min_funding_coverage: float = 0.90) -> dict:
    """Build source-explicit coverage manifests from SQLite without modifying it."""
    if not str(venue_id).strip() or not all(str(x).strip() for x in
            (candle_source, funding_source, l2_source, mark_source)):
        raise ValueError("venue_id and each exact evidence source are required")
    if min_l2_hours < 0 or expected_interval_seconds <= 0 or max_gap_seconds <= 0:
        raise ValueError("coverage thresholds must be positive")
    if not 0 <= min_density <= 1 or stale_after_seconds <= 0:
        raise ValueError("density must be in [0,1] and staleness must be positive")
    if not isinstance(minimum_depth_levels, int) or minimum_depth_levels < 1:
        raise ValueError("minimum_depth_levels must be a positive integer")
    if not isinstance(depth_sample_interval_seconds, int) or depth_sample_interval_seconds < 1:
        raise ValueError("depth_sample_interval_seconds must be a positive integer")
    if mark_interval_seconds <= 0 or not 0 <= min_mark_density <= 1:
        raise ValueError("mark interval must be positive and density in [0,1]")
    if funding_interval_hours <= 0 or not 0 <= min_funding_coverage <= 1:
        raise ValueError("funding interval must be positive and coverage in [0,1]")
    if mark_source.strip().lower() != venue_id.strip().lower():
        raise ValueError("Mark Price source must match the selected venue")
    reference = _aware(now or datetime.now(UTC), "now")
    normalized_symbols = []
    for item in symbols:
        symbol = str(item).strip().upper()
        if not symbol or symbol in normalized_symbols:
            raise ValueError("symbols must be non-empty and unique")
        normalized_symbols.append(symbol)
    if not normalized_symbols:
        raise ValueError("at least one symbol is required")
    path = Path(database_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    uri = f"file:{path.as_posix()}?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=10) as db:
        db.execute("PRAGMA query_only=ON")
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        required = {"candles", "funding_settlements", "futures_l2_snapshot_metadata", "order_book_snapshots", "order_book_levels"}
        missing = sorted(required - tables)
        if missing:
            raise ValueError(f"research database missing required evidence tables: {missing}")
        reports = [
            _read_symbol(
                db, symbol, venue_id=venue_id.strip().lower(), candle_source=candle_source.strip().lower(),
                funding_source=funding_source.strip().lower(),
                l2_source=l2_source.strip().lower(), mark_source=mark_source.strip().lower(),
                timeframe=timeframe,
                expected_interval_seconds=expected_interval_seconds, now=reference,
                min_l2_hours=min_l2_hours, min_density=min_density,
                max_gap_seconds=max_gap_seconds, stale_after_seconds=stale_after_seconds,
                minimum_depth_levels=minimum_depth_levels,
                depth_sample_interval_seconds=depth_sample_interval_seconds,
                mark_interval_seconds=mark_interval_seconds, min_mark_density=min_mark_density,
                funding_interval_hours=funding_interval_hours,
                min_funding_coverage=min_funding_coverage,
            )
            for symbol in normalized_symbols
        ]
    for report in reports:
        report["venue_id"] = venue_id.strip().lower()
    policy = {
        "venue_id": venue_id.strip().lower(),
        "candle_source": candle_source.strip().lower(),
        "funding_source": funding_source.strip().lower(),
        "l2_source": l2_source.strip().lower(),
        "mark_source": mark_source.strip().lower(),
        "timeframe": timeframe,
        "minimum_l2_duration_hours": min_l2_hours,
        "expected_l2_interval_seconds": expected_interval_seconds,
        "minimum_l2_density": min_density,
        "maximum_l2_gap_seconds": max_gap_seconds,
        "stale_after_seconds": stale_after_seconds,
        "minimum_depth_levels_per_side": minimum_depth_levels,
        "depth_sample_interval_seconds": depth_sample_interval_seconds,
        "mark_observation_interval_seconds": mark_interval_seconds,
        "minimum_mark_density": min_mark_density,
        "funding_settlement_interval_hours": funding_interval_hours,
        "minimum_funding_window_coverage": min_funding_coverage,
        "fees_and_slippage": "must be verified/calibrated separately",
    }
    payload = {"schema_version": SCHEMA_VERSION, "generated_at": reference.isoformat(),
               "policy": policy, "symbols": reports}
    fingerprint_payload = {
        "schema_version": SCHEMA_VERSION,
        "policy": policy,
        "symbols": [
            {"symbol": row["symbol"], "data_fingerprint": row["data_fingerprint"]}
            for row in reports
        ],
    }
    return {
        **payload, "manifest_fingerprint": _digest(fingerprint_payload),
        "status": "ELIGIBLE_FOR_FURTHER_RESEARCH" if reports and all(
            not row["reasons"] for row in reports
        ) else "BLOCKED",
        "eligible_for_costed_oos": False, "edge_gate_compatible": False,
        "execution_authorized": False, "dispatch_enabled": False,
        "live_trading_enabled": False, "read_only": True,
        "limitations": [
            "This is a coverage/provenance manifest, not a trade-level cost ledger.",
            "A venue_id is an explicit caller assertion; source identifiers are retained separately.",
            "Depth ladders are validated at deterministic one-minute samples plus the latest snapshot; every trade fill still requires exact depth-walk replay.",
            "Mark Price freshness and density are checked against the exact selected venue.",
            "Funding coverage is measured against the configured settlement interval and capture window.",
            "Fee tier must be verified and slippage calibrated before costed OOS evaluation.",
        ],
    }
