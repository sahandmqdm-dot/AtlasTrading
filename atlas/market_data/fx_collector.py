"""Background FX quote collector. Started only by the mobile server main process."""
from __future__ import annotations
import threading
import time
from pathlib import Path

_STOP = threading.Event()
_THREAD: threading.Thread | None = None


def collect_once(db_path: str | Path | None = None) -> dict:
    from atlas.market_data.iran_fx import fetch_iran_fx
    from atlas.market_data.fx_history import FXHistoryStore
    result = fetch_iran_fx()
    path = db_path or (Path(__file__).resolve().parents[2] / "runtime" / "fx_history.sqlite3")
    store = FXHistoryStore(path)
    recv = float(result.get("received_at") or result.get("timestamp") or time.time())
    saved = 0
    for quote in result.get("sources", []):
        try:
            store.add(quote["provider"], "USDT", quote["rate_toman"],
                      source_timestamp=quote.get("timestamp"), received_timestamp=recv,
                      basis=quote.get("basis", "provider_quote"))
            saved += 1
        except (KeyError, TypeError, ValueError):
            continue
    if result.get("rate_toman") and result.get("source_count", 0) >= 1:
        try:
            store.add("AtlasConsensus", "USDT", result["rate_toman"],
                      source_timestamp=None, received_timestamp=recv,
                      basis="median_consensus")
            saved += 1
        except (TypeError, ValueError):
            pass
    return {"status": result.get("status"), "source_count": result.get("source_count", 0),
            "saved": saved, "received_at": recv, "stale": result.get("stale", False)}


def _loop(interval_seconds: int, db_path: str | Path | None):
    while not _STOP.is_set():
        try:
            collect_once(db_path)
        except Exception:
            # Collector is non-critical; dashboard remains operational.
            pass
        _STOP.wait(interval_seconds)


def start_collector(interval_seconds: int = 60, db_path: str | Path | None = None):
    global _THREAD
    if interval_seconds < 15:
        raise ValueError("FX collection interval must be at least 15 seconds")
    if _THREAD is not None and _THREAD.is_alive():
        return _THREAD
    _STOP.clear()
    _THREAD = threading.Thread(target=_loop, args=(interval_seconds, db_path),
                              name="atlas-fx-history", daemon=True)
    _THREAD.start()
    return _THREAD


def stop_collector(timeout: float = 2.0):
    _STOP.set()
    if _THREAD is not None and _THREAD.is_alive():
        _THREAD.join(timeout=timeout)
