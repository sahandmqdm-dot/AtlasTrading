"""Read-only Bybit all-liquidation WebSocket capture and rolling evidence.

This collector is symbol-scoped, deduplicated, persisted to SQLite, and fails
closed when its public stream heartbeat or event sample is insufficient.
"""
from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class LiquidationSnapshot:
    symbol: str
    source: str
    window_seconds: int
    observed_at: datetime
    last_heartbeat_at: datetime | None
    event_count: int
    long_liquidated_notional: float
    short_liquidated_notional: float
    imbalance: float | None
    valid: bool
    reason: str


def parse_all_liquidation_frame(raw: str | bytes, expected_symbol: str) -> list[dict[str, Any]]:
    """Validate Bybit allLiquidation frame; Buy means long liquidation."""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("liquidation frame must be an object")
    topic = str(payload.get("topic", ""))
    if topic != f"allLiquidation.{expected_symbol}":
        raise ValueError("liquidation topic/symbol mismatch")
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise ValueError("liquidation data must be a list")
    parsed: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or str(row.get("s", "")).upper() != expected_symbol:
            raise ValueError("liquidation event symbol mismatch")
        side = str(row.get("S", ""))
        if side not in {"Buy", "Sell"}:
            raise ValueError("invalid liquidation side")
        event_ms = int(row["T"])
        quantity = float(row["v"])
        price = float(row["p"])
        if event_ms <= 0 or not math.isfinite(quantity) or not math.isfinite(price) or quantity <= 0 or price <= 0:
            raise ValueError("invalid liquidation timestamp/quantity/price")
        event_time = datetime.fromtimestamp(event_ms / 1000, tz=UTC)
        age = (datetime.now(UTC) - event_time).total_seconds()
        if age < -5 or age > 120:
            raise ValueError("liquidation event is stale or future-dated")
        parsed.append({
            "symbol": expected_symbol, "event_ms": event_ms, "side": side,
            "quantity": quantity, "price": price, "notional": quantity * price,
        })
    return parsed


class BybitLiquidationCollector:
    endpoint = "wss://stream.bybit.com/v5/public/linear"

    def __init__(self, symbol: str, database: str | Path = "runtime/state/bybit_liquidations.sqlite3") -> None:
        normalized = symbol.strip().upper()
        if not normalized.endswith("USDT") or not normalized[:-4].isalnum():
            raise ValueError("symbol must be a USDT linear perpetual")
        self.symbol = normalized
        self.database = str(database)
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._connected = False
        self._last_heartbeat: datetime | None = None
        self._last_error: str | None = None
        self._ws: Any = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.database, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _init_db(self) -> None:
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS liquidation_events (
                symbol TEXT NOT NULL, event_ms INTEGER NOT NULL, side TEXT NOT NULL,
                quantity REAL NOT NULL, price REAL NOT NULL, notional REAL NOT NULL,
                received_at TEXT NOT NULL, PRIMARY KEY(symbol,event_ms,side,quantity,price)
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_liq_symbol_time ON liquidation_events(symbol,event_ms)")

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name=f"bybit-liq-{self.symbol}", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    def _on_open(self, ws: Any) -> None:
        with self._lock:
            self._connected = True
            self._last_heartbeat = datetime.now(UTC)
            self._last_error = None
        ws.send(json.dumps({"op": "subscribe", "args": [f"allLiquidation.{self.symbol}"]}))

    def _on_pong(self, ws: Any, message: Any) -> None:
        with self._lock:
            self._last_heartbeat = datetime.now(UTC)

    def _on_message(self, ws: Any, message: str | bytes) -> None:
        if isinstance(message, (str, bytes)):
            try:
                payload = json.loads(message)
            except (UnicodeDecodeError, json.JSONDecodeError):
                return
            if isinstance(payload, dict):
                if payload.get("op") in {"pong", "subscribe"}:
                    if payload.get("success", True):
                        with self._lock:
                            self._last_heartbeat = datetime.now(UTC)
                    return
                if payload.get("topic") != f"allLiquidation.{self.symbol}":
                    return
        try:
            events = parse_all_liquidation_frame(message, self.symbol)
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            with self._lock:
                self._last_error = f"invalid liquidation frame: {type(exc).__name__}: {str(exc)[:140]}"
            return
        received = datetime.now(UTC).isoformat()
        if events:
            with self._connect() as conn:
                conn.executemany(
                    "INSERT OR IGNORE INTO liquidation_events VALUES(?,?,?,?,?,?,?)",
                    [(e["symbol"], e["event_ms"], e["side"], e["quantity"], e["price"], e["notional"], received) for e in events],
                )
        with self._lock:
            self._last_heartbeat = datetime.now(UTC)

    def _on_error(self, ws: Any, error: Any) -> None:
        with self._lock:
            self._last_error = f"{type(error).__name__}: {str(error)[:180]}"

    def _on_close(self, ws: Any, status_code: Any, message: Any) -> None:
        with self._lock:
            self._connected = False

    def _run(self) -> None:
        try:
            import websocket
        except ImportError as exc:
            with self._lock:
                self._last_error = "websocket-client dependency unavailable"
            return
        while not self._stop.is_set():
            app = websocket.WebSocketApp(
                self.endpoint, on_open=self._on_open, on_message=self._on_message,
                on_error=self._on_error, on_close=self._on_close, on_pong=self._on_pong,
            )
            with self._lock:
                self._ws = app
            try:
                app.run_forever(ping_interval=20, ping_timeout=10, reconnect=0)
            except Exception as exc:
                with self._lock:
                    self._last_error = f"{type(exc).__name__}: {str(exc)[:180]}"
            with self._lock:
                self._connected = False
                self._ws = None
            self._stop.wait(3)

    def snapshot(self, *, window_seconds: int = 900, max_heartbeat_age_seconds: int = 35,
                 min_events: int = 3) -> LiquidationSnapshot:
        if window_seconds <= 0 or max_heartbeat_age_seconds <= 0 or min_events < 1:
            raise ValueError("invalid liquidation snapshot limits")
        now = datetime.now(UTC)
        cutoff_ms = int((now - timedelta(seconds=window_seconds)).timestamp() * 1000)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT side, COUNT(*), SUM(notional), MAX(event_ms) FROM liquidation_events WHERE symbol=? AND event_ms>=? GROUP BY side",
                (self.symbol, cutoff_ms),
            ).fetchall()
        long_count = short_count = 0
        long_notional = short_notional = 0.0
        latest_ms = 0
        for side, count, notional, event_ms in rows:
            latest_ms = max(latest_ms, int(event_ms or 0))
            if side == "Buy":
                long_count += int(count); long_notional += float(notional or 0)
            elif side == "Sell":
                short_count += int(count); short_notional += float(notional or 0)
        total = long_notional + short_notional
        event_count = long_count + short_count
        with self._lock:
            heartbeat = self._last_heartbeat
            connected = self._connected
            error = self._last_error
        heartbeat_age = None if heartbeat is None else (now - heartbeat).total_seconds()
        if not connected:
            valid, reason = False, error or "websocket_disconnected"
        elif heartbeat_age is None or heartbeat_age > max_heartbeat_age_seconds or heartbeat_age < -5:
            valid, reason = False, "websocket_heartbeat_stale"
        elif event_count < min_events or total <= 0:
            valid, reason = False, "insufficient_liquidation_events"
        else:
            valid, reason = True, "validated_bybit_all_liquidation_stream"
        imbalance = None if total <= 0 else (short_notional - long_notional) / total
        return LiquidationSnapshot(
            symbol=self.symbol, source="bybit_all_liquidation_websocket", window_seconds=window_seconds,
            observed_at=now, last_heartbeat_at=heartbeat, event_count=event_count,
            long_liquidated_notional=long_notional, short_liquidated_notional=short_notional,
            imbalance=imbalance, valid=valid, reason=reason,
        )


_COLLECTORS: dict[str, BybitLiquidationCollector] = {}
_COLLECTORS_LOCK = threading.RLock()


def get_bybit_liquidation_collector(symbol: str) -> BybitLiquidationCollector:
    normalized = symbol.strip().upper()
    with _COLLECTORS_LOCK:
        collector = _COLLECTORS.get(normalized)
        if collector is None:
            collector = BybitLiquidationCollector(normalized)
            _COLLECTORS[normalized] = collector
        collector.start()
        return collector
