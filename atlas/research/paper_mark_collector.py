"""Concurrent, fail-closed public mark-price collection for paper analytics."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from math import isfinite
from typing import Iterable


def _symbol(value: str) -> str:
    normalized = str(value).strip().upper().replace("/", "").replace("-", "").replace("_", "")
    if normalized.endswith("SWAP"):
        normalized = normalized[:-4]
    return normalized


def _validated_mark(provider, requested_symbol: str, payload: object, *, now: datetime,
                    max_age_seconds: int) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("provider returned a non-object mark payload")
    if _symbol(payload.get("symbol", "")) != _symbol(requested_symbol):
        raise ValueError("mark symbol does not match requested instrument")
    if str(payload.get("source", "")).strip().lower() != str(provider.name).strip().lower():
        raise ValueError("mark source/provider mismatch")
    price = payload.get("mark_price")
    if isinstance(price, bool) or not isinstance(price, (int, float)) or not isfinite(float(price)) or price <= 0:
        raise ValueError("mark price must be finite and positive")
    raw_ts = payload.get("timestamp")
    stamp = datetime.fromisoformat(raw_ts.replace("Z", "+00:00")) if isinstance(raw_ts, str) else raw_ts
    if not isinstance(stamp, datetime) or stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("mark timestamp must be timezone-aware")
    age = (now - stamp.astimezone(UTC)).total_seconds()
    if age < -5 or age > max_age_seconds:
        raise ValueError(f"stale/future mark (age={age:.1f}s)")
    return {
        "price": float(price),
        "timestamp": stamp.astimezone(UTC).isoformat(),
        "source": str(provider.name).strip().lower(),
        "mark_kind": "exchange_mark_price",
        "age_seconds": round(max(0.0, age), 3),
    }


def collect_paper_mark_snapshots(
    symbols: Iterable[str],
    providers: Iterable[object],
    *,
    max_age_seconds: int = 30,
    max_workers: int = 8,
    now: datetime | None = None,
) -> dict:
    """Fetch marks concurrently by symbol, with ordered provider failover per symbol.

    Providers must expose name and fetch_mark_price(symbol). Only exchange mark
    prices are accepted; last/close/index values are never substituted.
    """
    if isinstance(max_age_seconds, bool) or not isinstance(max_age_seconds, int) or max_age_seconds < 1:
        raise ValueError("max_age_seconds must be a positive integer")
    if isinstance(max_workers, bool) or not isinstance(max_workers, int) or not 1 <= max_workers <= 32:
        raise ValueError("max_workers must be between 1 and 32")
    current = now or datetime.now(UTC)
    if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    current = current.astimezone(UTC)
    provider_list = tuple(providers)
    if not provider_list:
        raise ValueError("at least one mark provider is required")
    names = [str(getattr(p, "name", "")).strip().lower() for p in provider_list]
    if any(not name for name in names) or len(names) != len(set(names)):
        raise ValueError("provider names must be non-empty and unique")
    requested = tuple(dict.fromkeys(str(s).strip().upper() for s in symbols if str(s).strip()))
    if not requested:
        return {"status": "EMPTY", "marks": {}, "symbols": {}, "execution_enabled": False}

    def fetch_one(symbol: str) -> tuple[str, dict]:
        errors = []
        for provider in provider_list:
            fetch = getattr(provider, "fetch_mark_price", None)
            if not callable(fetch):
                errors.append(f"{provider.name}: mark endpoint unsupported")
                continue
            try:
                payload = fetch(symbol)
                return symbol, _validated_mark(
                    provider, symbol, payload, now=current, max_age_seconds=max_age_seconds
                )
            except Exception as exc:
                errors.append(f"{provider.name}: {type(exc).__name__}: {exc}")
        return symbol, {"status": "UNAVAILABLE", "errors": errors}

    results = {}
    with ThreadPoolExecutor(max_workers=min(max_workers, len(requested)),
                            thread_name_prefix="atlas-paper-mark") as pool:
        futures = {pool.submit(fetch_one, symbol): symbol for symbol in requested}
        for future in as_completed(futures):
            symbol, result = future.result()
            results[symbol] = result

    marks = {symbol: result for symbol, result in results.items() if "price" in result}
    status = "AVAILABLE" if len(marks) == len(requested) else ("PARTIAL" if marks else "UNAVAILABLE")
    return {
        "status": status,
        "marks": marks,
        "symbols": results,
        "requested_symbols": len(requested),
        "available_symbols": len(marks),
        "provider_priority": names,
        "checked_at": current.isoformat(),
        "max_mark_age_seconds": max_age_seconds,
        "execution_enabled": False,
        "advisory_only": True,
    }
