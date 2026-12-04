"""Read-only L2 depth-impact characterization; not realized slippage calibration.

This report estimates immediate, quote-observed market impact by walking captured
Futures depth. It deliberately does not infer latency, market movement, fees, or
actual execution slippage without exchange fill records.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Iterable

SCHEMA_VERSION = "atlas-depth-impact-characterization-v1"
FUTURES_SCOPE = "FUTURES_LINEAR_USDT_PERPETUAL"


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return value.astimezone(UTC)


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("database timestamp must be timezone-aware")
    return parsed.astimezone(UTC)


def _quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))]


def _walk(levels: list[tuple[float, float]], quantity: float, participation: float) -> tuple[float | None, float]:
    remaining = quantity
    quote_value = 0.0
    filled = 0.0
    for price, available in levels:
        capacity = available * participation
        take = min(remaining, capacity)
        if take <= 0:
            continue
        quote_value += take * price
        filled += take
        remaining -= take
        if remaining <= max(1e-12, quantity * 1e-10):
            break
    ratio = min(1.0, filled / quantity) if quantity > 0 else 0.0
    return (quote_value / filled if ratio >= 1.0 - 1e-9 and filled > 0 else None), ratio


def build_depth_impact_report(
    database_path: str | Path,
    symbols: Iterable[str],
    *,
    venue_id: str,
    l2_source: str,
    now: datetime | None = None,
    lookback_hours: float = 24.0,
    sample_interval_seconds: int = 60,
    max_samples_per_symbol: int = 2000,
    minimum_depth_levels: int = 10,
    notionals_usdt: Iterable[float] = (100.0, 250.0, 500.0, 1000.0),
    per_level_participation: float = 0.10,
    max_snapshot_age_seconds: float = 10.0,
    max_receive_delay_seconds: float = 5.0,
    minimum_samples_for_characterization: int = 100,
) -> dict:
    """Characterize immediate book impact using deterministic time-bucket samples.

    No writes are made. Source/venue identity, Futures scope, sequence continuity,
    timestamp freshness, top-of-book projection and ordered positive depth are checked.
    """
    current = _utc(now or datetime.now(UTC))
    venue = str(venue_id).strip().lower()
    source = str(l2_source).strip().lower()
    if not venue or not source or not source.startswith(venue + "_"):
        raise ValueError("L2 source must be explicitly namespaced to the selected venue")
    if lookback_hours <= 0 or sample_interval_seconds < 1 or max_samples_per_symbol < 1:
        raise ValueError("lookback, sampling interval and sample cap must be positive")
    if minimum_depth_levels < 1 or not 0 < per_level_participation <= 1:
        raise ValueError("invalid depth or participation configuration")
    notionals = tuple(float(x) for x in notionals_usdt)
    if not notionals or any(not math.isfinite(x) or x <= 0 for x in notionals):
        raise ValueError("notionals must be finite positive USDT values")
    if max_snapshot_age_seconds <= 0 or max_receive_delay_seconds <= 0:
        raise ValueError("freshness limits must be positive")

    db = sqlite3.connect(f"file:{Path(database_path).resolve()}?mode=ro", uri=True, timeout=20)
    db.row_factory = sqlite3.Row
    try:
        required = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        needed = {"futures_l2_snapshot_metadata", "order_book_snapshots", "order_book_levels"}
        if not needed.issubset(required):
            raise RuntimeError("required Futures L2 tables are missing")
        symbol_reports = []
        for symbol in sorted({str(s).strip().upper() for s in symbols if str(s).strip()}):
            cutoff = (current - timedelta(hours=lookback_hours)).isoformat()
            metadata = db.execute(
                """SELECT exchange_ts,receive_ts,sequence_quality,exchange_age_seconds,
                          market_scope,execution_authorized
                   FROM futures_l2_snapshot_metadata
                   WHERE symbol=? AND source=? AND market_scope=? AND execution_authorized=1
                     AND exchange_ts>=? AND exchange_ts<=?
                   ORDER BY exchange_ts""",
                (symbol, source, FUTURES_SCOPE, cutoff, current.isoformat()),
            ).fetchall()
            chosen: list[sqlite3.Row] = []
            valid_metadata: list[sqlite3.Row] = []
            buckets: set[int] = set()
            for row in metadata:
                try:
                    exchange_ts, receive_ts = _parse(row["exchange_ts"]), _parse(row["receive_ts"])
                    delay = (receive_ts - exchange_ts).total_seconds()
                    age = float(row["exchange_age_seconds"])
                except (TypeError, ValueError, OverflowError):
                    continue
                if (row["sequence_quality"] != "SEQUENCE_CONTIGUOUS"
                        or not math.isfinite(age) or age < 0 or age > max_snapshot_age_seconds
                        or delay < 0 or delay > max_receive_delay_seconds):
                    continue
                valid_metadata.append(row)
                bucket = int(exchange_ts.timestamp()) // sample_interval_seconds
                if bucket not in buckets:
                    chosen.append(row)
                    buckets.add(bucket)
            if chosen and chosen[-1]["exchange_ts"] != metadata[-1]["exchange_ts"]:
                # Include latest authorized observation even if it shares a bucket.
                latest = valid_metadata[-1] if valid_metadata else None
                if latest is not None and latest["exchange_ts"] not in {x["exchange_ts"] for x in chosen}:
                    chosen.append(latest)
            if len(chosen) > max_samples_per_symbol:
                stride = (len(chosen) - 1) / (max_samples_per_symbol - 1) if max_samples_per_symbol > 1 else len(chosen)
                chosen = [chosen[min(len(chosen)-1, round(i * stride))] for i in range(max_samples_per_symbol)]

            timestamps = [r["exchange_ts"] for r in chosen]
            books: dict[str, dict] = {}
            for offset in range(0, len(timestamps), 300):
                batch = timestamps[offset:offset + 300]
                if not batch:
                    continue
                marks = ",".join("?" for _ in batch)
                for row in db.execute(
                    f"""SELECT timestamp,best_bid,best_ask,bid_size,ask_size
                        FROM order_book_snapshots WHERE symbol=? AND source=?
                        AND timestamp IN ({marks})""", (symbol, source, *batch)):
                    books[row["timestamp"]] = dict(row)
            ladders: dict[str, dict[str, list[tuple[float, float]]]] = {}
            for offset in range(0, len(timestamps), 300):
                batch = timestamps[offset:offset + 300]
                if not batch:
                    continue
                marks = ",".join("?" for _ in batch)
                for row in db.execute(
                    f"""SELECT timestamp,side,level,price,quantity FROM order_book_levels
                        WHERE symbol=? AND source=? AND timestamp IN ({marks})
                        ORDER BY timestamp,side,level""", (symbol, source, *batch)):
                    try:
                        price, qty, level = float(row["price"]), float(row["quantity"]), int(row["level"])
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if math.isfinite(price) and math.isfinite(qty) and price > 0 and qty > 0:
                        ladders.setdefault(row["timestamp"], {}).setdefault(row["side"], []).append((level, price, qty))

            per_size = {n: {"buy": [], "sell": [], "buy_filled": 0, "sell_filled": 0,
                            "buy_unfilled": 0, "sell_unfilled": 0, "buy_fill_ratios": [],
                            "sell_fill_ratios": []} for n in notionals}
            rejected = {"missing_top": 0, "missing_depth": 0, "invalid_projection": 0}
            accepted = 0
            sample_evidence = []
            for meta in chosen:
                ts = meta["exchange_ts"]
                book = books.get(ts)
                sides = ladders.get(ts, {})
                sample_evidence.append({
                    "exchange_ts": ts, "receive_ts": meta["receive_ts"],
                    "sequence_quality": meta["sequence_quality"],
                    "exchange_age_seconds": float(meta["exchange_age_seconds"]),
                    "market_scope": meta["market_scope"],
                    "execution_authorized": int(meta["execution_authorized"]),
                    "top_of_book": book,
                    "depth": {side: values for side, values in sides.items()},
                })
                if not book:
                    rejected["missing_top"] += 1
                    continue
                parsed = {}
                valid = True
                for side in ("bid", "ask"):
                    levels = sorted(sides.get(side, []), key=lambda x: x[0])
                    if len(levels) < minimum_depth_levels or [x[0] for x in levels[:minimum_depth_levels]] != list(range(minimum_depth_levels)):
                        valid = False
                        break
                    prices = [x[1] for x in levels[:minimum_depth_levels]]
                    if side == "bid" and any(a <= b for a, b in zip(prices, prices[1:])):
                        valid = False
                    if side == "ask" and any(a >= b for a, b in zip(prices, prices[1:])):
                        valid = False
                    parsed[side] = [(x[1], x[2]) for x in levels[:minimum_depth_levels]]
                if not valid:
                    rejected["missing_depth"] += 1
                    continue
                try:
                    best_bid, best_ask = float(book["best_bid"]), float(book["best_ask"])
                    bid_size, ask_size = float(book["bid_size"]), float(book["ask_size"])
                    if not all(math.isfinite(x) and x > 0 for x in (best_bid,best_ask,bid_size,ask_size)) or best_ask <= best_bid:
                        raise ValueError
                    if (abs(parsed["bid"][0][0] - best_bid) > best_bid * 1e-8
                            or abs(parsed["ask"][0][0] - best_ask) > best_ask * 1e-8
                            or abs(parsed["bid"][0][1] - bid_size) > max(1e-10, bid_size * 1e-6)
                            or abs(parsed["ask"][0][1] - ask_size) > max(1e-10, ask_size * 1e-6)):
                        raise ValueError
                except (TypeError, ValueError, OverflowError):
                    rejected["invalid_projection"] += 1
                    continue
                mid = (best_bid + best_ask) / 2.0
                accepted += 1
                for notional, values in per_size.items():
                    qty = notional / mid
                    buy_vwap, buy_ratio = _walk(parsed["ask"], qty, per_level_participation)
                    sell_vwap, sell_ratio = _walk(parsed["bid"], qty, per_level_participation)
                    values["buy_fill_ratios"].append(buy_ratio)
                    values["sell_fill_ratios"].append(sell_ratio)
                    if buy_vwap is None:
                        values["buy_unfilled"] += 1
                    else:
                        values["buy_filled"] += 1
                        values["buy"].append((buy_vwap - mid) / mid * 10000.0)
                    if sell_vwap is None:
                        values["sell_unfilled"] += 1
                    else:
                        values["sell_filled"] += 1
                        values["sell"].append((mid - sell_vwap) / mid * 10000.0)

            size_reports = []
            for notional, values in per_size.items():
                buy, sell = values["buy"], values["sell"]
                size_reports.append({
                    "notional_usdt": notional,
                    "sample_count": accepted,
                    "buy_fill_count": values["buy_filled"], "sell_fill_count": values["sell_filled"],
                    "buy_fill_rate": round(values["buy_filled"] / accepted, 4) if accepted else 0.0,
                    "sell_fill_rate": round(values["sell_filled"] / accepted, 4) if accepted else 0.0,
                    "buy_average_impact_bps": round(sum(buy)/len(buy), 4) if buy else None,
                    "buy_p50_impact_bps": round(_quantile(buy, .50), 4) if buy else None,
                    "buy_p90_impact_bps": round(_quantile(buy, .90), 4) if buy else None,
                    "buy_p95_impact_bps": round(_quantile(buy, .95), 4) if buy else None,
                    "sell_average_impact_bps": round(sum(sell)/len(sell), 4) if sell else None,
                    "sell_p50_impact_bps": round(_quantile(sell, .50), 4) if sell else None,
                    "sell_p90_impact_bps": round(_quantile(sell, .90), 4) if sell else None,
                    "sell_p95_impact_bps": round(_quantile(sell, .95), 4) if sell else None,
                    "average_fill_ratio_buy": round(sum(values["buy_fill_ratios"])/len(values["buy_fill_ratios"]), 4) if accepted else 0.0,
                    "average_fill_ratio_sell": round(sum(values["sell_fill_ratios"])/len(values["sell_fill_ratios"]), 4) if accepted else 0.0,
                })
            sample_times = [r["exchange_ts"] for r in chosen]
            sample_span_hours = (( _parse(sample_times[-1]) - _parse(sample_times[0])).total_seconds() / 3600
                                 if len(sample_times) > 1 else 0.0)
            expected_samples = sample_span_hours * 3600 / sample_interval_seconds + 1 if sample_times else 0.0
            sample_density = min(1.0, len(sample_times) / expected_samples) if expected_samples else 0.0
            fingerprint_payload = {
                "symbol": symbol, "venue": venue, "source": source,
                "timestamps": sample_times, "sample_evidence": sample_evidence,
                "accepted": accepted, "rejected": rejected, "notionals": size_reports,
                "parameters": [lookback_hours, sample_interval_seconds, minimum_depth_levels,
                               per_level_participation, max_snapshot_age_seconds,
                               max_receive_delay_seconds],
            }
            fingerprint = hashlib.sha256(json.dumps(fingerprint_payload, sort_keys=True,
                separators=(",", ":"), allow_nan=False).encode()).hexdigest()
            reasons = []
            if accepted < minimum_samples_for_characterization:
                reasons.append("INSUFFICIENT_SAMPLE_SIZE_FOR_STABLE_CHARACTERIZATION")
            reasons.append("NO_ACTUAL_EXECUTION_FILLS_FOR_REALIZED_SLIPPAGE_CALIBRATION")
            symbol_reports.append({
                "symbol": symbol, "venue_id": venue, "l2_source": source,
                "scan_start": cutoff, "scan_end": current.isoformat(),
                "candidate_sample_count": len(chosen), "accepted_sample_count": accepted,
                "first_sample_timestamp": sample_times[0] if sample_times else None,
                "last_sample_timestamp": sample_times[-1] if sample_times else None,
                "sample_span_hours": round(sample_span_hours, 4),
                "sample_density": round(sample_density, 4),
                "rejected_samples": rejected,
                "sample_interval_seconds": sample_interval_seconds,
                "minimum_depth_levels_per_side": minimum_depth_levels,
                "per_level_participation_cap": per_level_participation,
                "notional_impact": size_reports,
                "data_fingerprint": fingerprint,
                "characterization_status": "DEPTH_IMPACT_CHARACTERIZED" if accepted >= minimum_samples_for_characterization else "INSUFFICIENT_DATA",
                "realized_slippage_calibrated": False,
                "reasons": reasons,
            })
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "created_at": current.isoformat(),
            "status": "CHARACTERIZATION_ONLY",
            "venue_id": venue, "l2_source": source,
            "read_only": True, "execution_authorized": False,
            "dispatch_enabled": False, "live_trading_enabled": False,
            "actual_execution_fill_records_available": False,
            "realized_slippage_calibrated": False,
            "limitations": [
                "Impact is simulated from timestamped visible L2 depth and mid-price, not measured from actual fills.",
                "The 10% per-level participation cap is a conservative model parameter, not an empirically validated market-impact law.",
                "No latency, queue position, adverse selection, hidden liquidity, market movement, fees, or funding is included.",
                "Unfilled notionals are reported as unfilled; no extrapolation beyond captured depth is performed.",
                "This report must not be used to set a production slippage parameter or authorize a strategy.",
            ],
            "symbols": symbol_reports,
        }
        fingerprint_payload = {key: value for key, value in manifest.items() if key != "created_at"}
        manifest["manifest_fingerprint"] = hashlib.sha256(json.dumps(fingerprint_payload, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        return manifest
    finally:
        db.close()
