#!/usr/bin/env python3
"""Capture Bitget USDT-perpetual books50 WebSocket snapshots with sequence validation.

The local book is execution-authorized only after a full snapshot and validated
incremental pseq/seq continuity. Any gap invalidates the book until a new snapshot.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import signal
import sqlite3
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas.research.ohlcv_store import OHLCVDatasetStore
from atlas.operations.storage_health import storage_health

ENDPOINT = "wss://ws.bitget.com/v3/ws/public"
SOURCE = "bitget_linear_ws"
STOP = False


def utc_now() -> datetime:
    return datetime.now(UTC)


def quote_age_is_fresh(age_seconds: float, max_age_seconds: float) -> bool:
    """Return whether an exchange-timestamped quote is safe to persist."""
    return 0.0 <= age_seconds <= max_age_seconds


def global_feed_is_stale(last_fresh_by_symbol: dict[str, float], now_monotonic: float,
                         max_silence_seconds: float) -> bool:
    """Trip only when every subscribed symbol has stopped producing fresh frames."""
    if not last_fresh_by_symbol or max_silence_seconds <= 0:
        return False
    return all(
        now_monotonic - last_fresh >= max_silence_seconds
        for last_fresh in last_fresh_by_symbol.values()
    )


def _levels(raw: Any, side: str) -> dict[float, float]:
    if not isinstance(raw, list):
        raise ValueError(f"{side} levels must be a list")
    result: dict[float, float] = {}
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            raise ValueError("invalid level shape")
        price, size = float(item[0]), float(item[1])
        if not (price > 0 and size >= 0):
            raise ValueError("invalid price or size")
        if price in result:
            raise ValueError("duplicate price in update")
        result[price] = size
    return result


class SequenceBook:
    def __init__(self, symbol: str, depth: int = 50):
        self.symbol = symbol.upper()
        self.depth = depth
        self.bids: dict[float, float] = {}
        self.asks: dict[float, float] = {}
        self.seq: int | None = None
        self.awaiting_first_update = False
        self.valid = False
        self.last_exchange_ts: datetime | None = None
        self.last_reason = "awaiting_initial_snapshot"

    def _apply_side(self, target: dict[float, float], changes: dict[float, float]) -> None:
        for price, size in changes.items():
            if size == 0:
                target.pop(price, None)
            else:
                target[price] = size

    def apply(self, frame: dict[str, Any]) -> dict[str, Any]:
        action = frame.get("action")
        data = frame.get("data")
        arg = frame.get("arg") or {}
        if str(arg.get("symbol", "")).upper() != self.symbol:
            raise ValueError("symbol mismatch")
        if arg.get("topic") != "books50" or arg.get("instType") != "usdt-futures":
            raise ValueError("unexpected channel")
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            raise ValueError("missing order book payload")
        row = data[0]
        seq = int(row["seq"])
        pseq = int(row.get("pseq", 0))
        ts = datetime.fromtimestamp(int(row["ts"]) / 1000, tz=UTC)

        if action == "snapshot":
            bids, asks = _levels(row.get("b", []), "bid"), _levels(row.get("a", []), "ask")
            if not bids or not asks:
                raise ValueError("empty initial book")
            self.bids, self.asks = bids, asks
            self.seq = seq
            self.awaiting_first_update = True
            self.valid = True
            self.last_exchange_ts = ts
            self.last_reason = "snapshot_initialized"
            return {"action": action, "seq": seq, "pseq": pseq, "exchange_ts": ts}

        if action != "update":
            raise ValueError(f"unsupported action: {action}")
        if not self.valid or self.seq is None:
            self.last_reason = "update_without_snapshot"
            raise ValueError(self.last_reason)
        if self.awaiting_first_update:
            # Bitget specifies that the snapshot seq must lie inside the first
            # incremental update's [pseq, seq] range; it need not equal pseq.
            if not (pseq <= self.seq <= seq):
                self.valid = False
                self.last_reason = f"first_update_range_mismatch_snapshot_{self.seq}_range_{pseq}_{seq}"
                raise ValueError(self.last_reason)
            self.awaiting_first_update = False
        elif pseq != self.seq:
            self.valid = False
            self.last_reason = f"sequence_gap_expected_pseq_{self.seq}_got_{pseq}"
            raise ValueError(self.last_reason)
        if seq <= self.seq:
            self.valid = False
            self.last_reason = "non_monotonic_sequence"
            raise ValueError(self.last_reason)

        bids = _levels(row.get("b", []), "bid")
        asks = _levels(row.get("a", []), "ask")
        self._apply_side(self.bids, bids)
        self._apply_side(self.asks, asks)
        self.seq = seq
        self.last_exchange_ts = ts
        self.last_reason = "sequence_contiguous"
        self.bids = dict(sorted(self.bids.items(), reverse=True)[:self.depth])
        self.asks = dict(sorted(self.asks.items())[:self.depth])
        return {"action": action, "seq": seq, "pseq": pseq, "exchange_ts": ts}

    def materialized(self) -> tuple[list[list[float]], list[list[float]]]:
        bids = [[p, q] for p, q in sorted(self.bids.items(), reverse=True)[:self.depth] if q > 0]
        asks = [[p, q] for p, q in sorted(self.asks.items())[:self.depth] if q > 0]
        if not bids or not asks or bids[0][0] >= asks[0][0]:
            raise ValueError("empty or crossed materialized order book")
        return bids, asks


def _init_db(path: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path, timeout=15) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""CREATE TABLE IF NOT EXISTS futures_l2_ws_sequence_events (
            symbol TEXT NOT NULL, source TEXT NOT NULL, exchange_ts TEXT,
            receive_ts TEXT NOT NULL, action TEXT, seq TEXT, pseq TEXT,
            sequence_valid INTEGER NOT NULL, reason TEXT NOT NULL,
            PRIMARY KEY(symbol,source,receive_ts)
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_l2_ws_seq_symbol_time ON futures_l2_ws_sequence_events(symbol,source,receive_ts)")


def _record_event(buffer: list[tuple], symbol: str, receive_ts: datetime, action: str | None,
                  seq: int | None, pseq: int | None, exchange_ts: datetime | None,
                  valid: bool, reason: str) -> None:
    buffer.append((symbol, SOURCE, exchange_ts.isoformat() if exchange_ts else None,
                   receive_ts.isoformat(), action, str(seq) if seq is not None else None,
                   str(pseq) if pseq is not None else None, int(valid), reason[:180]))


def _flush_events(db_path: str, buffer: list[tuple]) -> None:
    if not buffer:
        return
    with sqlite3.connect(db_path, timeout=15) as db:
        db.executemany("""INSERT OR IGNORE INTO futures_l2_ws_sequence_events
            VALUES(?,?,?,?,?,?,?,?,?)""", buffer)
    buffer.clear()


def persist_book(store: OHLCVDatasetStore, db_path: str, book: SequenceBook,
                 receive_ts: datetime, max_age_seconds: float) -> bool:
    if not book.valid or book.last_exchange_ts is None:
        return False
    age = (receive_ts - book.last_exchange_ts).total_seconds()
    if age < 0 or age > max_age_seconds:
        raise ValueError(f"book timestamp outside freshness bounds: {age:.3f}s")
    bids, asks = book.materialized()
    # Exchange timestamps have millisecond resolution. Multiple valid updates can
    # share one millisecond, while the legacy L2 schema keys snapshots by timestamp.
    # Keep sequence continuity, but persist only the first observation per timestamp.
    with sqlite3.connect(db_path, timeout=15) as db:
        exists = db.execute(
            "SELECT 1 FROM order_book_levels WHERE symbol=? AND timestamp=? AND source=? LIMIT 1",
            (book.symbol, book.last_exchange_ts.isoformat(), SOURCE),
        ).fetchone()
    if exists:
        return False
    store.add_order_book_l2_snapshot({
        "symbol": book.symbol, "timestamp": book.last_exchange_ts,
        "source": SOURCE, "bids": bids, "asks": asks,
    })
    with sqlite3.connect(db_path, timeout=15) as db:
        db.execute("""INSERT OR IGNORE INTO futures_l2_snapshot_metadata
            (symbol,exchange_ts,receive_ts,source,processing_ts,snapshot_mode,
             sequence_quality,exchange_age_seconds,market_scope,execution_authorized)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (book.symbol, book.last_exchange_ts.isoformat(), receive_ts.isoformat(),
             SOURCE, utc_now().isoformat(), "WEBSOCKET_BOOKS50_INCREMENTAL_MATERIALIZED",
             "SEQUENCE_CONTIGUOUS", float(age), "FUTURES_LINEAR_USDT_PERPETUAL", 1))
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,DOGEUSDT")
    ap.add_argument("--depth", type=int, default=50)
    ap.add_argument("--max-age-seconds", type=float, default=10)
    ap.add_argument("--max-global-stale-seconds", type=float, default=15,
                    help="Reconnect only when every subscribed symbol has had no fresh frame for this long")
    ap.add_argument("--persist-interval-ms", type=int, default=500,
                    help="Persist a materialized book at most once per symbol per interval; all deltas are still sequence-checked")
    ap.add_argument("--database", default="runtime/state/research_90d_clean.sqlite3")
    ap.add_argument("--run-seconds", type=float, default=0, help="0 means run until stopped")
    args = ap.parse_args()
    if (not 1 <= args.depth <= 50 or not 0 < args.max_age_seconds <= 30
            or not 10 <= args.max_global_stale_seconds <= 300
            or args.run_seconds < 0 or args.persist_interval_ms < 100):
        ap.error("depth 1..50, max age 0..30s, global stale 10..300s, persist interval >=100ms and nonnegative run duration required")
    symbols = sorted({s.strip().upper() for s in args.symbols.split(",") if s.strip()})
    if not symbols:
        ap.error("at least one symbol is required")
    capacity = storage_health(ROOT)
    if not capacity["research_writes_allowed"]:
        print(json.dumps({"event": "paused", "reason": "STORAGE_CAPACITY_GUARD", "storage": capacity}), flush=True)
        return 4
    _init_db(args.database)
    lock_path = Path(args.database).parent / "bitget-futures-l2-ws.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_handle = lock_path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({"status": "already_running", "lock": str(lock_path)}), flush=True)
        return 3
    signal.signal(signal.SIGTERM, lambda *_: globals().__setitem__("STOP", True))
    signal.signal(signal.SIGINT, lambda *_: globals().__setitem__("STOP", True))
    try:
        import websocket
    except ImportError:
        print("ERROR websocket-client dependency unavailable", flush=True)
        return 2

    books = {s: SequenceBook(s, args.depth) for s in symbols}
    store = OHLCVDatasetStore(args.database)
    event_buffer: list[tuple] = []
    last_event_flush = time.monotonic()
    last_checkpoint = {s: 0.0 for s in symbols}
    last_persist = {s: 0.0 for s in symbols}
    last_stale_log = {s: 0.0 for s in symbols}
    started = time.monotonic()
    backoff = 2.0
    while not STOP and (args.run_seconds == 0 or time.monotonic() - started < args.run_seconds):
        capacity = storage_health(ROOT)
        if not capacity["research_writes_allowed"]:
            print(json.dumps({"event": "paused", "reason": "STORAGE_CAPACITY_GUARD", "storage": capacity}), flush=True)
            break
        ws = None
        try:
            ws = websocket.create_connection(ENDPOINT, timeout=15, enable_multithread=True)
            ws.settimeout(1.0)
            ws.send(json.dumps({"op": "subscribe", "args": [
                {"instType": "usdt-futures", "topic": "books50", "symbol": s}
                for s in symbols
            ]}))
            connected_at = time.monotonic()
            last_fresh_receive_monotonic = {s: connected_at for s in symbols}
            print(json.dumps({"event": "connected_subscribed", "symbols": symbols,
                              "channel": "books50", "source": SOURCE,
                              "global_stale_timeout_seconds": args.max_global_stale_seconds}), flush=True)
            last_ping = connected_at
            backoff = 2.0
            while not STOP:
                if args.run_seconds and time.monotonic() - started >= args.run_seconds:
                    break
                if time.monotonic() - last_ping >= 25:
                    ws.send("ping")
                    last_ping = time.monotonic()
                try:
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    timeout_now = time.monotonic()
                    if global_feed_is_stale(
                        last_fresh_receive_monotonic, timeout_now,
                        args.max_global_stale_seconds,
                    ):
                        stale_for = {
                            s: round(timeout_now - last_fresh_receive_monotonic[s], 1)
                            for s in symbols
                        }
                        print(json.dumps({"event": "global_stale_watchdog_triggered",
                                          "stale_seconds_by_symbol": stale_for,
                                          "action": "reconnect_and_resnapshot"}), flush=True)
                        raise RuntimeError("global_stale_feed_timeout")
                    continue
                receive_ts = utc_now()
                if raw in ("pong", "ping", None):
                    if raw == "ping":
                        ws.send("pong")
                    continue
                try:
                    frame = json.loads(raw)
                except (TypeError, json.JSONDecodeError):
                    continue
                if frame.get("event") == "error" or frame.get("event") == "subscribe":
                    print(json.dumps({"event": "control", "payload": frame}), flush=True)
                    if frame.get("event") == "error":
                        raise RuntimeError(f"subscription_error:{frame.get('msg', '')}")
                    continue
                arg = frame.get("arg") or {}
                symbol = str(arg.get("symbol", "")).upper()
                if symbol not in books:
                    continue
                action = frame.get("action")
                data = frame.get("data") or []
                first = data[0] if data and isinstance(data[0], dict) else {}
                seq = int(first["seq"]) if first.get("seq") is not None else None
                pseq = int(first["pseq"]) if first.get("pseq") is not None else None
                try:
                    event = books[symbol].apply(frame)
                except Exception as exc:
                    books[symbol].valid = False
                    _record_event(event_buffer, symbol, receive_ts, action, seq, pseq,
                                  books[symbol].last_exchange_ts, False,
                                  f"{type(exc).__name__}:{exc}")
                    _flush_events(args.database, event_buffer)
                    print(json.dumps({"event": "book_rejected", "symbol": symbol,
                                      "action": action, "seq": seq, "pseq": pseq,
                                      "reason": str(exc)[:160]}), flush=True)
                    # A sequence-invalid book cannot be repaired by later deltas.
                    # Drop the connection and require a fresh exchange snapshot.
                    raise RuntimeError(f"resnapshot_required:{symbol}") from exc
                now_mono = time.monotonic()
                # Validate every frame in memory, but persist only periodic sequence
                # checkpoints. Invalid frames are always persisted immediately.
                if action == "snapshot" or now_mono-last_checkpoint[symbol] >= 1.0:
                    checkpoint_action = "snapshot" if action == "snapshot" else "checkpoint"
                    _record_event(event_buffer, symbol, receive_ts, checkpoint_action, seq, pseq,
                                  event["exchange_ts"], True, "sequence_contiguous_checkpoint")
                    last_checkpoint[symbol] = now_mono
                if len(event_buffer) >= 200 or now_mono - last_event_flush >= 1.0:
                    _flush_events(args.database, event_buffer)
                    last_event_flush = now_mono
                age = (receive_ts-event["exchange_ts"]).total_seconds()
                if age < 0:
                    # Future-dated events are never persisted or authorized.
                    print(json.dumps({"event": "future_timestamp_rejected", "symbol": symbol,
                                      "seq": seq, "age_seconds": round(age, 3)}), flush=True)
                    continue
                if age > args.max_age_seconds:
                    # A single slow symbol must not restart the shared socket.
                    if now_mono - last_stale_log[symbol] >= 10.0:
                        print(json.dumps({"event": "stale_frame_skipped", "symbol": symbol,
                                          "seq": seq, "age_seconds": round(age, 3),
                                          "book_sequence_valid": books[symbol].valid}), flush=True)
                        last_stale_log[symbol] = now_mono
                    if global_feed_is_stale(
                        last_fresh_receive_monotonic, now_mono,
                        args.max_global_stale_seconds,
                    ):
                        stale_for = {
                            s: round(now_mono - last_fresh_receive_monotonic[s], 1)
                            for s in symbols
                        }
                        print(json.dumps({"event": "global_stale_watchdog_triggered",
                                          "stale_seconds_by_symbol": stale_for,
                                          "action": "reconnect_and_resnapshot"}), flush=True)
                        raise RuntimeError("global_stale_feed_timeout")
                    continue
                last_fresh_receive_monotonic[symbol] = now_mono
                persist_due = action == "snapshot" or (now_mono-last_persist[symbol]) >= args.persist_interval_ms/1000.0
                if not persist_due:
                    continue
                try:
                    saved = persist_book(store, args.database, books[symbol], receive_ts,
                                         args.max_age_seconds)
                    last_persist[symbol] = now_mono
                except Exception as exc:
                    books[symbol].valid = False
                    _record_event(event_buffer, symbol, receive_ts, action, seq, pseq,
                                  event["exchange_ts"], False,
                                  f"persist_error:{type(exc).__name__}:{exc}")
                    _flush_events(args.database, event_buffer)
                    print(json.dumps({"event": "book_rejected", "symbol": symbol,
                                      "action": action, "seq": seq, "pseq": pseq,
                                      "reason": str(exc)[:160]}), flush=True)
                    raise RuntimeError(f"resnapshot_required:{symbol}") from exc
                print(json.dumps({"event": "book_update", "symbol": symbol,
                                  "action": action, "seq": seq, "pseq": pseq,
                                  "saved": saved, "age_seconds": round(age, 3)}),
                      flush=True)
        except Exception as exc:
            print(json.dumps({"event": "connection_error", "error": type(exc).__name__,
                              "detail": str(exc)[:180]}), flush=True)
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
            for book in books.values():
                book.valid = False
            _flush_events(args.database, event_buffer)
        if not STOP and (args.run_seconds == 0 or time.monotonic() - started < args.run_seconds):
            time.sleep(backoff)
            backoff = min(10.0, backoff * 2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
