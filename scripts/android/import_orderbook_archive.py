#!/usr/bin/env python3
"""Validate/import normalized historical L2 CSV snapshots (read-only unless --apply).

CSV columns: timestamp,symbol,side,price,quantity
Each snapshot is represented by one row per price level. ZIP input must contain
exactly one CSV member. Timestamps may be ISO-8601 with timezone or Unix ms.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import sys
import zipfile
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from atlas.research.ohlcv_store import OHLCVDatasetStore

REQUIRED = {"timestamp", "symbol", "side", "price", "quantity"}


def _timestamp(value: str) -> datetime:
    raw = value.strip()
    try:
        if raw.isdigit():
            number = int(raw)
            if number <= 0:
                raise ValueError("timestamp must be positive")
            return datetime.fromtimestamp(number / 1000, tz=UTC)
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("ISO timestamps must include timezone")
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"invalid timestamp {value!r}: {exc}") from exc


def _open_csv(path: Path):
    if path.suffix.lower() == ".zip":
        archive = zipfile.ZipFile(path)
        members = [x for x in archive.namelist() if x.lower().endswith(".csv") and not x.endswith("/")]
        if len(members) != 1:
            archive.close()
            raise ValueError("ZIP must contain exactly one .csv file")
        return archive, archive.open(members[0], "r")
    if path.name.lower().endswith(".csv.gz"):
        return None, gzip.open(path, "rt", encoding="utf-8-sig", newline="")
    return None, path.open("r", encoding="utf-8-sig", newline="")


def iter_snapshots(path: str | Path, source: str) -> Iterator[dict]:
    file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise FileNotFoundError(file_path)
    archive, raw = _open_csv(file_path)
    try:
        import io
        stream = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") if file_path.suffix.lower() == ".zip" else raw
        reader = csv.DictReader(stream)
        headers = {str(x).strip().lower() for x in (reader.fieldnames or [])}
        if not REQUIRED.issubset(headers):
            raise ValueError(f"CSV missing required columns: {sorted(REQUIRED - headers)}")
        grouped = None
        previous_key = None
        for line_no, row in enumerate(reader, start=2):
            clean = {str(k).strip().lower(): (v or "").strip() for k, v in row.items() if k}
            symbol = clean["symbol"].upper()
            if not symbol.endswith("USDT") or not symbol[:-4].isalnum():
                raise ValueError(f"line {line_no}: unsupported symbol {symbol!r}; expected USDT perpetual")
            side_raw = clean["side"].lower()
            side = {"bid": "bid", "buy": "bid", "b": "bid", "ask": "ask", "sell": "ask", "a": "ask"}.get(side_raw)
            if side is None:
                raise ValueError(f"line {line_no}: side must be bid/ask")
            timestamp = _timestamp(clean["timestamp"])
            key = (symbol, timestamp.isoformat())
            if previous_key is not None and key < previous_key:
                raise ValueError(f"line {line_no}: rows must be sorted by symbol then timestamp")
            previous_key = key
            try:
                price, quantity = Decimal(clean["price"]), Decimal(clean["quantity"])
            except InvalidOperation as exc:
                raise ValueError(f"line {line_no}: invalid price or quantity") from exc
            if not price.is_finite() or not quantity.is_finite() or price <= 0 or quantity <= 0:
                raise ValueError(f"line {line_no}: price and quantity must be finite and positive")
            if grouped is None or (grouped["symbol"], grouped["timestamp"].isoformat()) != key:
                if grouped is not None:
                    yield grouped
                grouped = {"symbol": symbol, "timestamp": timestamp, "source": source,
                           "bids": [], "asks": []}
            grouped["bids" if side == "bid" else "asks"].append([price, quantity])
        if grouped is not None:
            yield grouped
    finally:
        raw.close()
        if archive is not None:
            archive.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="CSV, CSV.GZ, or ZIP containing one CSV")
    parser.add_argument("--source", required=True, choices=("bitget_archive", "okx_archive"))
    parser.add_argument("--apply", action="store_true", help="Persist after validation; default is dry-run")
    parser.add_argument("--database", default=str(ROOT / "runtime/state/research_90d_clean.sqlite3"))
    args = parser.parse_args()
    store = OHLCVDatasetStore(Path(args.database).expanduser()) if args.apply else None
    validator_context = None
    validator = None
    if not args.apply:
        from tempfile import TemporaryDirectory
        validator_context = TemporaryDirectory()
        validator = OHLCVDatasetStore(Path(validator_context.name) / "validate.sqlite3")
    counts = {"snapshots": 0, "levels": 0, "added": 0, "duplicates": 0, "symbols": set()}
    try:
      for row in iter_snapshots(args.input, args.source):
        # Reuse the store's strict L2 validation in an isolated in-memory DB for dry-run.
        if args.apply:
            added = store.add_order_book_l2_snapshot(row)
        else:
            added = validator.add_order_book_l2_snapshot(row)
        counts["snapshots"] += 1
        counts["levels"] += len(row["bids"]) + len(row["asks"])
        counts["added"] += int(added)
        counts["duplicates"] += int(not added)
        counts["symbols"].add(row["symbol"])
    finally:
        if validator_context is not None:
            validator_context.cleanup()
    counts["symbols"] = sorted(counts["symbols"])
    print(json.dumps({"status": "imported" if args.apply else "validated_only",
                      "source": args.source, "input": str(Path(args.input).expanduser()),
                      "database": str(Path(args.database).expanduser()), **counts}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
