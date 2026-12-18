"""Background-capable FX collector; no order or account endpoints."""
from __future__ import annotations

import threading
import time
from pathlib import Path

_STOP = threading.Event()
_THREAD: threading.Thread | None = None


def collect_once(db_path: str | Path | None = None) -> dict:
    from atlas.market_data.iran_fx import fetch_iran_fx
    from atlas.market_data.fx_history import FXHistoryStore
    from atlas.market_data.price_to_day import fetch_usd_irr

    result = fetch_iran_fx()
    path = db_path or (Path(__file__).resolve().parents[2] / "runtime" / "fx_history.sqlite3")
    store = FXHistoryStore(path)
    recv = float(result.get("received_at") or result.get("timestamp") or time.time())
    saved = 0

    # USDT quotes form their own consensus; USD cash is intentionally excluded.
    if not result.get("stale", False):
        for quote in result.get("sources", []):
            try:
                store.add(
                    quote["provider"], "USDT", quote["rate_toman"],
                    source_timestamp=quote.get("timestamp"), received_timestamp=recv,
                    basis=quote.get("basis", "provider_quote"),
                )
                saved += 1
            except (KeyError, TypeError, ValueError):
                continue
    if not result.get("stale", False) and result.get("rate_toman") and result.get("source_count", 0) >= 1:
        try:
            store.add(
                "AtlasConsensus", "USDT", result["rate_toman"],
                source_timestamp=None, received_timestamp=recv,
                basis="median_consensus",
            )
            saved += 1
        except (TypeError, ValueError):
            pass

    usd_result = {"status": "unavailable", "stale": True}
    try:
        usd_result = fetch_usd_irr()
        # FXHistoryStore stores normalized Toman prices. Market key USD keeps
        # this observation segregated from the USDT consensus/history.
        if not usd_result.get("stale", True):
            store.add(
                "PriceToDay", "USD", float(usd_result["rate_toman_per_usd"]),
                source_timestamp=usd_result["source_timestamp"],
                received_timestamp=usd_result["received_timestamp"],
                basis=usd_result["basis"],
            )
            saved += 1
    except Exception as exc:
        usd_result = {"status": "unavailable", "stale": True, "error": type(exc).__name__}

    return {
        "status": result.get("status"),
        "source_count": result.get("source_count", 0),
        "saved": saved,
        "received_at": recv,
        "stale": result.get("stale", False),
        "usd_irr_status": usd_result.get("status"),
        "usd_irr_stale": usd_result.get("stale", True),
        "usd_irr_source_time": usd_result.get("source_time"),
    }


def _loop(interval_seconds: int, db_path: str | Path | None):
    while not _STOP.is_set():
        try:
            collect_once(db_path)
        except Exception:
            # Collector is non-critical; dashboard and research remain available.
            pass
        _STOP.wait(interval_seconds)


def start_collector(interval_seconds: int = 60, db_path: str | Path | None = None):
    global _THREAD
    if interval_seconds < 15:
        raise ValueError("FX collection interval must be at least 15 seconds")
    if _THREAD is not None and _THREAD.is_alive():
        return _THREAD
    _STOP.clear()
    _THREAD = threading.Thread(
        target=_loop, args=(interval_seconds, db_path),
        name="atlas-fx-history", daemon=True,
    )
    _THREAD.start()
    return _THREAD


def stop_collector(timeout: float = 2.0):
    _STOP.set()
    if _THREAD is not None and _THREAD.is_alive():
        _THREAD.join(timeout=timeout)
