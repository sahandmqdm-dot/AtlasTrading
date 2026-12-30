"""Multiplexed public Gate USDT perpetual order-book collector."""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from typing import Awaitable, Callable

from .adapters.gate import GatePublicAdapter
from .adapters.gate_ws import GateOrderBookState, GateSequenceGap, GateWebSocketError

logger = logging.getLogger("atlas_edge.gate_multi_ws")


class GateMultiSymbolSession:
    """One public WS connection with independent sequence state per contract."""

    ENDPOINT = "wss://fx-ws.gateio.ws/v4/ws/usdt"
    CHANNEL = "futures.order_book_update"

    def __init__(
        self, symbols: list[str], on_book: Callable[[dict], Awaitable[None]],
        depth: int = 20, frequency: str = "100ms",
        max_symbols_per_connection: int = 40, idle_timeout: float = 45.0,
        connect_timeout: float = 10.0, rest_semaphore=None,
    ):
        if not symbols:
            raise ValueError("gate_symbols_required")
        if depth not in (20, 50, 100):
            raise ValueError("unsupported_gate_depth")
        if frequency not in ("20ms", "100ms"):
            raise ValueError("unsupported_gate_ws_frequency")
        if frequency == "20ms" and depth != 20:
            raise ValueError("gate_20ms_requires_depth_20")
        normalized = [GatePublicAdapter._symbol(s) for s in symbols]
        if len(set(normalized)) != len(normalized):
            raise ValueError("duplicate_gate_symbols")
        if len(normalized) > max_symbols_per_connection:
            raise ValueError("gate_connection_symbol_limit_exceeded")
        self.symbols = tuple(normalized)
        self.on_book = on_book
        self.depth = depth
        self.frequency = frequency
        self.idle_timeout = idle_timeout
        self.connect_timeout = connect_timeout
        self.adapter = GatePublicAdapter()
        self.rest_semaphore = rest_semaphore or asyncio.Semaphore(3)
        self.states = {s: GateOrderBookState(s, depth) for s in self.symbols}
        self.symbol_messages = {s: 0 for s in self.symbols}
        self.symbol_accepted = {s: 0 for s in self.symbols}
        self.symbol_gaps = {s: 0 for s in self.symbols}
        self.symbol_resnapshots = {s: 0 for s in self.symbols}
        self.message_count = 0
        self.gap_count = 0
        self.resnapshot_count = 0
        self.acknowledged: set[str] = set()
        self.pending_updates: list[dict] = []

    async def _subscribe(self, ws, symbol: str):
        request = {
            "time": int(time.time()), "channel": self.CHANNEL, "event": "subscribe",
            "payload": [symbol, self.frequency, str(self.depth)],
        }
        await ws.send(json.dumps(request, separators=(",", ":")))
        # Gate may interleave updates for already-subscribed symbols before the
        # next subscription ACK. Preserve those frames instead of misclassifying them.
        deadline = asyncio.get_running_loop().time() + self.connect_timeout
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise asyncio.TimeoutError(f"gate_subscription_ack_timeout:{symbol}")
            response = json.loads(await asyncio.wait_for(ws.recv(), timeout=remaining))
            if response.get("channel") == self.CHANNEL and response.get("event") == "subscribe":
                payload = response.get("payload") or []
                ack_symbol = payload[0] if payload else None
                result = response.get("result") or {}
                if response.get("error") or result.get("status") != "success":
                    raise GateWebSocketError(f"gate_subscription_rejected:{symbol}")
                if ack_symbol == symbol:
                    self.acknowledged.add(symbol)
                    return
                # ACK for another request is not silently discarded.
                raise GateWebSocketError("gate_subscription_ack_symbol_mismatch")
            if response.get("channel") == self.CHANNEL and response.get("event") == "update":
                self.pending_updates.append(response)
                continue
            if response.get("error"):
                raise GateWebSocketError("gate_server_error_during_subscribe")

    async def _bootstrap(self, symbol: str):
        async with self.rest_semaphore:
            raw = await asyncio.to_thread(self.adapter.fetch_orderbook, symbol, self.depth)
        result = await self.on_book(self.states[symbol].load_rest_snapshot(raw))
        if not isinstance(result, dict) or result.get("accepted"):
            self.symbol_accepted[symbol] += 1

    async def _handle_update(self, message: dict):
        result = message.get("result")
        if not isinstance(result, dict):
            raise GateWebSocketError("gate_update_result_missing")
        symbol = result.get("s")
        if symbol not in self.states:
            return
        time_ms = message.get("time_ms")
        if time_ms is not None:
            result = dict(result)
            result["_available_at_ms"] = int(time_ms)
        elif message.get("time_us") is not None:
            result = dict(result)
            result["_available_at_ms"] = int(message["time_us"]) // 1000
        elif message.get("time") is not None:
            result = dict(result)
            result["_available_at_ms"] = int(message["time"]) * 1000
        self.message_count += 1
        self.symbol_messages[symbol] += 1
        try:
            payload = self.states[symbol].apply_update(result)
        except GateSequenceGap:
            self.gap_count += 1
            self.symbol_gaps[symbol] += 1
            self.states[symbol].valid = False
            await self._bootstrap(symbol)
            self.resnapshot_count += 1
            self.symbol_resnapshots[symbol] += 1
            return
        if payload is not None:
            accepted = await self.on_book(payload)
            if not isinstance(accepted, dict) or accepted.get("accepted"):
                self.symbol_accepted[symbol] += 1

    async def run_once(self):
        try:
            from websockets.asyncio.client import connect
        except ImportError:
            from websockets import connect

        self.acknowledged.clear()
        self.pending_updates.clear()
        async with connect(
            self.ENDPOINT, open_timeout=self.connect_timeout, ping_interval=None,
            ping_timeout=20, close_timeout=5, max_size=2_000_000, max_queue=4096,
            additional_headers={"X-Gate-Size-Decimal": "1", "timeUnit": "microsecond"},
        ) as ws:
            for symbol in self.symbols:
                await self._subscribe(ws, symbol)
            if self.acknowledged != set(self.symbols):
                raise GateWebSocketError("gate_subscription_set_incomplete")

            # Subscription precedes REST snapshots; deltas are buffered and sequence-checked.
            # Bootstrap in bounded parallelism: sequential REST snapshots made later
            # symbols stale before their first persistence at 30+ symbols per venue.
            bootstrap_results = await asyncio.gather(
                *(self._bootstrap(symbol) for symbol in self.symbols),
                return_exceptions=True,
            )
            bootstrap_errors = [
                result for result in bootstrap_results
                if isinstance(result, BaseException)
            ]
            if bootstrap_errors:
                raise GateWebSocketError(
                    f"gate_snapshot_bootstrap_failed:{len(bootstrap_errors)}"
                ) from bootstrap_errors[0]
            pending, self.pending_updates = self.pending_updates, []
            for message in pending:
                await self._handle_update(message)

            while True:
                raw = await asyncio.wait_for(ws.recv(), timeout=self.idle_timeout)
                message = json.loads(raw)
                if message.get("channel") != self.CHANNEL or message.get("event") != "update":
                    if message.get("error"):
                        raise GateWebSocketError("gate_server_error_message")
                    continue
                await self._handle_update(message)

    async def run_forever(self, stop: asyncio.Event):
        delay = 1.0
        while not stop.is_set():
            try:
                await self.run_once()
                delay = 1.0
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("gate_multi_symbol_session_failed")
                if stop.is_set():
                    break
                await asyncio.sleep(min(30.0, delay) * random.uniform(0.8, 1.2))
                delay = min(30.0, delay * 2)