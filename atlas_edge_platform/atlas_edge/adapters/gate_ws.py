"""Gate.io public futures WebSocket order-book session with sequence-safe REST sync."""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from decimal import Decimal, InvalidOperation
from typing import Awaitable, Callable

from .gate import GatePublicAdapter, GateMarketDataError

logger = logging.getLogger("atlas_edge.gate_ws")


class GateWebSocketError(RuntimeError):
    pass


class GateSequenceGap(GateWebSocketError):
    pass


class GateOrderBookState:
    """Local depth state; incremental updates are accepted only without sequence gaps."""

    def __init__(self, symbol: str, depth: int = 100):
        if depth not in (20, 50, 100):
            raise ValueError("unsupported_gate_depth")
        self.symbol = GatePublicAdapter._symbol(symbol)
        self.depth = depth
        self.bids: dict[Decimal, Decimal] = {}
        self.asks: dict[Decimal, Decimal] = {}
        self.last_update_id: int | None = None
        self.exchange_ts_ms: int | None = None
        self.available_at_ms: int | None = None
        self.snapshot_id: str | None = None
        self.valid = False

    @staticmethod
    def _levels(rows):
        output = {}
        for row in rows:
            if not isinstance(row, dict):
                raise GateMarketDataError("invalid_gate_ws_level")
            try:
                price = Decimal(str(row.get("p")))
                size = Decimal(str(row.get("s")))
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise GateMarketDataError("invalid_gate_ws_decimal") from exc
            if not price.is_finite() or price <= 0 or not size.is_finite() or size < 0:
                raise GateMarketDataError("invalid_gate_ws_level_value")
            if size > 0:
                output[price] = size
        return output

    def load_rest_snapshot(self, payload: dict):
        if not isinstance(payload, dict):
            raise GateMarketDataError("invalid_gate_rest_snapshot")
        raw_id = payload.get("id")
        if raw_id is None:
            raise GateMarketDataError("gate_snapshot_missing_sequence")
        try:
            base_id = int(raw_id)
            bids = self._levels(payload.get("bids", []))
            asks = self._levels(payload.get("asks", []))
            stamp = payload.get("update", payload.get("current"))
            ts_ms = int(Decimal(str(stamp)) * 1000) if stamp is not None else None
            available_stamp = payload.get("current", stamp)
            available_ms = int(Decimal(str(available_stamp)) * 1000) if available_stamp is not None else ts_ms
        except (ValueError, TypeError, InvalidOperation) as exc:
            raise GateMarketDataError("invalid_gate_rest_snapshot_fields") from exc
        if base_id < 0 or not bids or not asks:
            raise GateMarketDataError("empty_or_invalid_gate_snapshot")
        if max(bids) >= min(asks):
            raise GateMarketDataError("crossed_gate_snapshot")
        self.bids, self.asks = bids, asks
        self.last_update_id = base_id
        self.exchange_ts_ms = ts_ms
        self.available_at_ms = available_ms
        self.snapshot_id = str(base_id)
        self.valid = True
        self._trim()
        return self.as_payload("rest_snapshot")

    def apply_update(self, result: dict):
        if not self.valid or self.last_update_id is None:
            raise GateSequenceGap("snapshot_required")
        if not isinstance(result, dict) or result.get("s") != self.symbol:
            raise GateWebSocketError("gate_symbol_mismatch")
        try:
            first_id, last_id = int(result["U"]), int(result["u"])
            timestamp = int(result.get("t_us", int(result["t"]) * 1000))
        except (KeyError, TypeError, ValueError) as exc:
            raise GateMarketDataError("gate_update_missing_sequence_or_timestamp") from exc
        if first_id > last_id or last_id < 0 or timestamp <= 0:
            raise GateMarketDataError("invalid_gate_update_metadata")

        if result.get("full") is True:
            bids = self._levels(result.get("b", []))
            asks = self._levels(result.get("a", []))
            if not bids or not asks or max(bids) >= min(asks):
                raise GateMarketDataError("invalid_gate_full_snapshot")
            self.bids, self.asks = bids, asks
            self.last_update_id = last_id
            self.exchange_ts_ms = timestamp // 1000
            self.snapshot_id = str(last_id)
            self._trim()
            return self.as_payload("websocket_full_snapshot")

        expected = self.last_update_id + 1
        if last_id < expected:
            return None
        if first_id > expected:
            self.valid = False
            raise GateSequenceGap(
                f"expected_update_id={expected};received_range={first_id}-{last_id}"
            )
        self._apply_side(self.bids, result.get("b", []))
        self._apply_side(self.asks, result.get("a", []))
        if not self.bids or not self.asks or max(self.bids) >= min(self.asks):
            self.valid = False
            raise GateMarketDataError("invalid_local_book_after_update")
        self.last_update_id = last_id
        self.exchange_ts_ms = timestamp // 1000
        self.available_at_ms = int(result.get("_available_at_ms") or self.exchange_ts_ms)
        self._trim()
        return self.as_payload("websocket_incremental")

    @staticmethod
    def _apply_side(book, rows):
        for row in rows:
            try:
                price, size = Decimal(str(row["p"])), Decimal(str(row["s"]))
            except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
                raise GateMarketDataError("invalid_gate_delta") from exc
            if not price.is_finite() or price <= 0 or not size.is_finite() or size < 0:
                raise GateMarketDataError("invalid_gate_delta_value")
            if size == 0:
                book.pop(price, None)
            else:
                book[price] = size

    def _trim(self):
        self.bids = dict(sorted(self.bids.items(), reverse=True)[: self.depth])
        self.asks = dict(sorted(self.asks.items())[: self.depth])

    def as_payload(self, source):
        if not self.valid or not self.bids or not self.asks:
            raise GateWebSocketError("orderbook_not_valid")
        return {
            "venue": "gate",
            "symbol": self.symbol,
            "market_type": "PERPETUAL",
            "bids": [[format(p, "f"), format(s, "f")] for p, s in sorted(self.bids.items(), reverse=True)],
            "asks": [[format(p, "f"), format(s, "f")] for p, s in sorted(self.asks.items())],
            "exchange_ts_ms": self.exchange_ts_ms,
            "available_at_ms": self.available_at_ms or self.exchange_ts_ms,
            "sequence": str(self.last_update_id),
            "snapshot_id": self.snapshot_id,
            "source": source,
            "sequence_valid": True,
        }


class GateOrderbookSession:
    """Unauthenticated market-data-only Gate WS client. No trading endpoints exist here."""

    ENDPOINT = "wss://fx-ws.gateio.ws/v4/ws/usdt"
    CHANNEL = "futures.order_book_update"

    def __init__(
        self,
        symbol: str,
        on_book: Callable[[dict], Awaitable[None]],
        adapter: GatePublicAdapter | None = None,
        depth: int = 100,
        frequency: str = "100ms",
        connect_timeout: float = 10.0,
        idle_timeout: float = 45.0,
    ):
        if frequency not in ("20ms", "100ms"):
            raise ValueError("unsupported_gate_ws_frequency")
        if frequency == "20ms" and depth != 20:
            raise ValueError("gate_20ms_requires_depth_20")
        self.symbol = GatePublicAdapter._symbol(symbol)
        self.on_book = on_book
        self.adapter = adapter or GatePublicAdapter()
        self.depth = depth
        self.frequency = frequency
        self.connect_timeout = connect_timeout
        self.idle_timeout = idle_timeout
        self.state = GateOrderBookState(self.symbol, depth)
        self.gap_count = 0
        self.message_count = 0

    async def _subscribe(self, ws):
        request = {
            "time": int(time.time()),
            "channel": self.CHANNEL,
            "event": "subscribe",
            "payload": [self.symbol, self.frequency, str(self.depth)],
        }
        await ws.send(json.dumps(request, separators=(",", ":")))
        raw = await asyncio.wait_for(ws.recv(), timeout=self.connect_timeout)
        response = json.loads(raw)
        if response.get("channel") != self.CHANNEL or response.get("event") != "subscribe":
            raise GateWebSocketError("unexpected_gate_subscription_ack")
        result = response.get("result") or {}
        if response.get("error") or result.get("status") != "success":
            raise GateWebSocketError("gate_subscription_rejected")

    async def run_once(self):
        try:
            from websockets.asyncio.client import connect
        except ImportError:
            try:
                from websockets import connect
            except ImportError as exc:
                raise RuntimeError("optional_dependency_missing:websockets>=12") from exc

        async with connect(
            self.ENDPOINT,
            open_timeout=self.connect_timeout,
            ping_interval=20,
            ping_timeout=20,
            close_timeout=5,
            max_size=2_000_000,
            max_queue=2048,
            additional_headers={"X-Gate-Size-Decimal": "1", "timeUnit": "microsecond"},
        ) as ws:
            await self._subscribe(ws)
            # REST snapshot is fetched only after subscription. Updates arriving during
            # the REST request remain buffered and are sequence-checked after the snapshot.
            raw_snapshot = await asyncio.to_thread(
                self.adapter.fetch_orderbook, self.symbol, self.depth
            )
            snapshot = self.state.load_rest_snapshot(raw_snapshot)
            await self.on_book(snapshot)

            while True:
                raw = await asyncio.wait_for(ws.recv(), timeout=self.idle_timeout)
                message = json.loads(raw)
                if message.get("channel") != self.CHANNEL or message.get("event") != "update":
                    if message.get("error"):
                        raise GateWebSocketError("gate_server_error_message")
                    continue
                result = message.get("result")
                if not isinstance(result, dict):
                    raise GateMarketDataError("gate_update_result_missing")
                self.message_count += 1
                if result.get("s") != self.symbol:
                    continue
                try:
                    payload = self.state.apply_update(result)
                except GateSequenceGap:
                    self.gap_count += 1
                    raise
                if payload is not None:
                    await self.on_book(payload)

    async def run_forever(self, stop: asyncio.Event):
        delay = 1.0
        while not stop.is_set():
            try:
                await self.run_once()
                delay = 1.0
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("gate_public_ws_session_failed")
                if stop.is_set():
                    break
                await asyncio.sleep(min(30.0, delay) * random.uniform(0.8, 1.2))
                delay = min(30.0, delay * 2)