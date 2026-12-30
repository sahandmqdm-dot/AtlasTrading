"""Read-only public USDT-perpetual WebSocket sessions for Bitget, MEXC and KuCoin."""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import urllib.request
import urllib.parse
import uuid
from dataclasses import dataclass, field

from .adapters.global_perp import (
    BitgetPublicAdapter, MexcPublicAdapter, KucoinFuturesPublicAdapter,
)
from .global_book_state import (
    BitgetBookState, MexcBookState, KucoinFuturesBookState,
    BookSequenceError, BookPayloadError,
)

logger = logging.getLogger("atlas_edge.global_perp_ws")


@dataclass
class SymbolRuntime:
    status: str = "PENDING"
    attempts: int = 0
    messages: int = 0
    accepted: int = 0
    rejected: int = 0
    duplicates: int = 0
    gaps: int = 0
    resnapshots: int = 0
    last_sequence: str | None = None
    last_error: str | None = None
    last_event_ms: int | None = None


@dataclass
class SessionStats:
    connections: int = 0
    reconnects: int = 0
    messages: int = 0
    errors: int = 0
    symbols: dict[str, SymbolRuntime] = field(default_factory=dict)


class _PublicSession:
    def __init__(
        self, symbols, on_book, *, stop, rest_concurrency=3, rest_semaphore=None
    ):
        if not symbols:
            raise ValueError("symbols_required")
        if len(set(symbols)) != len(symbols):
            raise ValueError("duplicate_symbols")
        self.symbols = tuple(symbols)
        self.on_book = on_book
        self.stop = stop
        self.rest_semaphore = rest_semaphore or asyncio.Semaphore(rest_concurrency)
        self.stats = SessionStats(symbols={s: SymbolRuntime() for s in symbols})

    def _status(self, symbol, status, error=None):
        item = self.stats.symbols[symbol]
        item.status = status
        item.last_error = str(error)[:500] if error else None

    async def _emit(self, symbol, payload):
        result = await self.on_book(payload)
        item = self.stats.symbols[symbol]
        item.last_sequence = payload.get("sequence")
        item.last_event_ms = payload.get("exchange_ts_ms")
        if isinstance(result, dict) and result.get("queued"):
            item.status = "PERSISTING"
            item.last_error = None
            return result
        if isinstance(result, dict) and not result.get("accepted") and not result.get("duplicate"):
            item.rejected += 1
            reasons = result.get("reasons") or ("event_not_persisted",)
            self._status(symbol, "QUALITY_REJECTED", ",".join(map(str, reasons)))
            return result
        if isinstance(result, dict) and result.get("duplicate"):
            item.duplicates += 1
        else:
            item.accepted += 1
        item.status = "ACTIVE"
        item.last_error = None
        return result

    async def _recv(self, ws, timeout=1.0):
        if self.stop.is_set():
            return None
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
            return raw
        except asyncio.TimeoutError:
            return None

    async def run_forever(self):
        delay = 1.0
        first = True
        while not self.stop.is_set():
            try:
                await self.run_once()
                delay = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.stats.errors += 1
                for symbol in self.symbols:
                    self._status(symbol, "RECONNECTING", exc)
                logger.warning("%s session reconnect: %s", self.venue, exc)
                if self.stop.is_set():
                    break
                self.stats.reconnects += 1
                try:
                    await asyncio.wait_for(self.stop.wait(), timeout=delay * random.uniform(0.8, 1.2))
                except asyncio.TimeoutError:
                    pass
                delay = min(30.0, delay * 2)
            first = False

    async def _heartbeat(self, ws):
        raise NotImplementedError

    async def run_once(self):
        raise NotImplementedError


class BitgetPublicWsSession(_PublicSession):
    venue = "bitget"
    ENDPOINT = "wss://ws.bitget.com/v2/ws/public"

    def __init__(self, symbols, on_book, stop, *, depth_channel="books", **kwargs):
        if depth_channel not in ("books", "books5", "books15"):
            raise ValueError("unsupported_bitget_depth_channel")
        if len(symbols) > 45:
            raise ValueError("bitget_shard_limit_45")
        super().__init__(symbols, on_book, stop=stop, **kwargs)
        self.depth_channel = depth_channel
        self.states = {s: BitgetBookState(s, depth=1000) for s in symbols}
        self.acknowledged = set()
        self.pending = []

    async def _heartbeat(self, ws):
        while not self.stop.is_set():
            await asyncio.sleep(30)
            await ws.send("ping")

    async def _handle(self, message):
        if not isinstance(message, dict):
            return
        arg = message.get("arg") or {}
        symbol = arg.get("instId")
        if symbol not in self.states:
            return
        item = self.stats.symbols[symbol]
        item.messages += 1
        self.stats.messages += 1
        try:
            payload = self.states[symbol].apply_message(message)
        except BookSequenceError as exc:
            item.gaps += 1
            self._status(symbol, "SEQUENCE_GAP", exc)
            raise
        except BookPayloadError as exc:
            item.last_error = str(exc)
            self._status(symbol, "PAYLOAD_ERROR", exc)
            return
        if payload is not None:
            await self._emit(symbol, payload)

    async def run_once(self):
        from websockets.asyncio.client import connect
        self.acknowledged.clear()
        self.pending.clear()
        async with connect(
            self.ENDPOINT, open_timeout=10, close_timeout=5,
            ping_interval=None, max_size=4_000_000, max_queue=8192,
        ) as ws:
            self.stats.connections += 1
            args = [
                {"instType": "USDT-FUTURES", "channel": self.depth_channel, "instId": s}
                for s in self.symbols
            ]
            await ws.send(json.dumps({"op": "subscribe", "args": args}, separators=(",", ":")))
            deadline = asyncio.get_running_loop().time() + 15
            while len(self.acknowledged) < len(self.symbols) and not self.stop.is_set():
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError("bitget_subscription_ack_timeout")
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                if raw == "pong":
                    continue
                message = json.loads(raw)
                if message.get("event") == "subscribe":
                    ack_symbol = (message.get("arg") or {}).get("instId")
                    if ack_symbol in self.states:
                        self.acknowledged.add(ack_symbol)
                        self._status(ack_symbol, "SUBSCRIBED")
                elif message.get("arg", {}).get("channel") == self.depth_channel:
                    self.pending.append(message)
                elif message.get("event") == "error":
                    raise RuntimeError(f"bitget_subscription_error:{message}")
            if self.stop.is_set():
                return
            if self.acknowledged != set(self.symbols):
                raise RuntimeError("bitget_subscription_set_incomplete")
            for message in self.pending:
                await self._handle(message)
            self.pending.clear()
            heartbeat = asyncio.create_task(self._heartbeat(ws))
            try:
                while not self.stop.is_set():
                    raw = await self._recv(ws)
                    if raw is None:
                        continue
                    if raw == "pong":
                        continue
                    message = json.loads(raw)
                    if message.get("event") == "error":
                        raise RuntimeError(f"bitget_server_error:{message}")
                    if message.get("arg", {}).get("channel") == self.depth_channel:
                        await self._handle(message)
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)


class MexcPublicWsSession(_PublicSession):
    venue = "mexc"
    ENDPOINT = "wss://contract.mexc.com/edge"

    def __init__(self, symbols, on_book, stop, *, depth_limit=100, **kwargs):
        if len(symbols) > 20:
            raise ValueError("mexc_shard_limit_20")
        super().__init__(symbols, on_book, stop=stop, **kwargs)
        self.adapter = MexcPublicAdapter()
        self.depth_limit = depth_limit
        self.states = {s: MexcBookState(s, depth=depth_limit) for s in symbols}
        self.pending = {s: [] for s in symbols}
        self.next_retry_at = {s: 0.0 for s in symbols}
        self.acknowledged = set()
        self._ack_index = 0

    async def _heartbeat(self, ws):
        while not self.stop.is_set():
            await asyncio.sleep(15)
            await ws.send(json.dumps({"method": "ping"}))

    async def _bootstrap(self, symbol):
        async with self.rest_semaphore:
            item = self.stats.symbols[symbol]
            item.attempts += 1
            self._status(symbol, "BOOTSTRAPPING")
            try:
                raw = await asyncio.to_thread(self.adapter.fetch_orderbook, symbol, self.depth_limit)
                payload = self.states[symbol].load_snapshot(raw)
                await self._emit(symbol, payload)
                self.next_retry_at[symbol] = 0.0
                pending, self.pending[symbol] = self.pending[symbol], []
                for message in pending:
                    await self._handle(message)
            except Exception as exc:
                self.next_retry_at[symbol] = asyncio.get_running_loop().time() + min(60.0, 2.0 ** min(item.attempts, 6))
                self._status(symbol, "BOOTSTRAP_FAILED", exc)
                raise

    async def _recover_gap(self, symbol, target_message):
        async with self.rest_semaphore:
            commits = await asyncio.to_thread(
                self.adapter.fetch_depth_commits, symbol, 1000
            )
        return self.states[symbol].recover_from_commits(commits, target_message)

    async def _handle(self, message):
        if not isinstance(message, dict) or message.get("channel") != "push.depth":
            return
        symbol = message.get("symbol")
        if symbol not in self.states:
            return
        item = self.stats.symbols[symbol]
        item.messages += 1
        self.stats.messages += 1
        state = self.states[symbol]
        if not state.valid:
            self.pending[symbol].append(message)
            if len(self.pending[symbol]) > 4096:
                self.pending[symbol].clear()
                self.next_retry_at[symbol] = asyncio.get_running_loop().time() + 1.0
                self._status(symbol, "PENDING_BUFFER_RESET", "pending_delta_buffer_limit")
                return
            if asyncio.get_running_loop().time() >= self.next_retry_at[symbol]:
                try:
                    await self._bootstrap(symbol)
                except Exception:
                    pass
            return
        try:
            payload = state.apply_message(message)
        except BookSequenceError as exc:
            item.gaps += 1
            self._status(symbol, "SEQUENCE_GAP", exc)
            try:
                recovered = await self._recover_gap(symbol, message)
                item.resnapshots += 1
                await self._emit(symbol, recovered)
            except Exception as recovery_exc:
                # The commits window may not cover a large gap. Fall back to a
                # fresh full snapshot; never resume from an unverified book.
                self._status(symbol, "DEPTH_COMMITS_RECOVERY_FAILED", recovery_exc)
                try:
                    await self._bootstrap(symbol)
                    item.resnapshots += 1
                except Exception as retry_exc:
                    self._status(symbol, "BOOTSTRAP_FAILED", retry_exc)
            return
        except BookPayloadError as exc:
            self._status(symbol, "PAYLOAD_ERROR", exc)
            return
        if payload is not None:
            await self._emit(symbol, payload)

    async def run_once(self):
        from websockets.asyncio.client import connect
        self.acknowledged.clear()
        self._ack_index = 0
        self.pending = {s: [] for s in self.symbols}
        self.next_retry_at = {s: 0.0 for s in self.symbols}
        async with connect(
            self.ENDPOINT, open_timeout=10, close_timeout=5,
            ping_interval=None, max_size=4_000_000, max_queue=8192,
        ) as ws:
            self.stats.connections += 1
            for symbol in self.symbols:
                await ws.send(json.dumps({
                    "method": "sub.depth",
                    "param": {"symbol": symbol, "compress": False},
                }))
                await asyncio.sleep(0.10)
            # Consume ACKs and buffer depth messages while bootstrapping snapshots.
            deadline = asyncio.get_running_loop().time() + 25
            while len(self.acknowledged) < len(self.symbols) and not self.stop.is_set():
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=min(remaining, 1.0))
                except asyncio.TimeoutError:
                    continue
                message = json.loads(raw)
                if message.get("channel") == "rs.sub.depth":
                    symbol = message.get("symbol")
                    if symbol not in self.states and message.get("data") == "success":
                        while self._ack_index < len(self.symbols) and self.symbols[self._ack_index] in self.acknowledged:
                            self._ack_index += 1
                        if self._ack_index < len(self.symbols):
                            symbol = self.symbols[self._ack_index]
                            self._ack_index += 1
                    if symbol in self.states and message.get("data") == "success":
                        self.acknowledged.add(symbol)
                        self._status(symbol, "SUBSCRIBED")
                elif message.get("channel") == "push.depth":
                    symbol = message.get("symbol")
                    if symbol in self.pending:
                        pending = self.pending[symbol]
                        pending.append(message)
                        if len(pending) > 4096:
                            pending.clear()
                            self._status(symbol, "PENDING_BUFFER_RESET", "ack_phase_buffer_limit")
                elif message.get("channel") == "rs.error":
                    symbol = message.get("symbol")
                    if symbol in self.states:
                        self._status(symbol, "SUBSCRIPTION_FAILED", message.get("data"))
            if self.stop.is_set():
                return
            if self.acknowledged != set(self.symbols):
                missing = sorted(set(self.symbols) - self.acknowledged)
                for symbol in missing:
                    self._status(symbol, "SUBSCRIPTION_ACK_TIMEOUT")
                raise TimeoutError(f"mexc_subscription_ack_incomplete:{len(missing)}")
            # Snapshot failures are isolated to their own symbols.
            results = await asyncio.gather(
                *(self._bootstrap(s) for s in self.symbols if s in self.acknowledged),
                return_exceptions=True,
            )
            for symbol, result in zip([s for s in self.symbols if s in self.acknowledged], results):
                if isinstance(result, Exception):
                    self._status(symbol, "BOOTSTRAP_FAILED", result)
            heartbeat = asyncio.create_task(self._heartbeat(ws))
            try:
                while not self.stop.is_set():
                    raw = await self._recv(ws)
                    if raw is None:
                        continue
                    if isinstance(raw, bytes):
                        raw = raw.decode("utf-8")
                    message = json.loads(raw)
                    if message.get("channel") == "pong":
                        continue
                    await self._handle(message)
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)


class KucoinFuturesPublicWsSession(_PublicSession):
    venue = "kucoin"
    TOKEN_URL = "https://api-futures.kucoin.com/api/v1/bullet-public"

    def __init__(self, symbols, on_book, stop, *, depth=100, **kwargs):
        if len(symbols) > 90:
            raise ValueError("kucoin_shard_limit_90")
        super().__init__(symbols, on_book, stop=stop, **kwargs)
        self.adapter = KucoinFuturesPublicAdapter()
        self.depth = depth
        self.states = {s: KucoinFuturesBookState(s, depth=depth) for s in symbols}
        self.pending = {s: [] for s in symbols}
        self.next_retry_at = {s: 0.0 for s in symbols}
        self.acknowledged = set()

    @classmethod
    def _public_token(cls):
        request = urllib.request.Request(
            cls.TOKEN_URL, data=b"", method="POST",
            headers={"Accept": "application/json", "User-Agent": "AtlasEdge/0.3"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if payload.get("code") != "200000":
            raise RuntimeError("kucoin_public_token_failed")
        data = payload["data"]
        server = data["instanceServers"][0]
        return data["token"], server

    async def _heartbeat(self, ws):
        ping_id = 0
        while not self.stop.is_set():
            await asyncio.sleep(15)
            ping_id += 1
            await ws.send(json.dumps({"id": f"atlas-ping-{ping_id}", "type": "ping"}))

    async def _bootstrap(self, symbol):
        async with self.rest_semaphore:
            item = self.stats.symbols[symbol]
            item.attempts += 1
            self._status(symbol, "BOOTSTRAPPING")
            try:
                raw = await asyncio.to_thread(self.adapter.fetch_orderbook, symbol)
                payload = self.states[symbol].load_snapshot(raw)
                await self._emit(symbol, payload)
                self.next_retry_at[symbol] = 0.0
                pending, self.pending[symbol] = self.pending[symbol], []
                for message in pending:
                    await self._handle(message)
            except Exception as exc:
                self.next_retry_at[symbol] = asyncio.get_running_loop().time() + min(60.0, 2.0 ** min(item.attempts, 6))
                self._status(symbol, "BOOTSTRAP_FAILED", exc)
                raise

    async def _handle(self, message):
        if not isinstance(message, dict) or message.get("type") != "message":
            return
        topic = message.get("topic", "")
        if not topic.startswith("/contractMarket/level2:"):
            return
        symbol = topic.split(":", 1)[1]
        if symbol not in self.states:
            return
        item = self.stats.symbols[symbol]
        item.messages += 1
        self.stats.messages += 1
        state = self.states[symbol]
        if not state.valid:
            self.pending[symbol].append(message)
            if len(self.pending[symbol]) > 4096:
                raise RuntimeError(f"kucoin_pending_buffer_overflow:{symbol}")
            if asyncio.get_running_loop().time() >= self.next_retry_at[symbol]:
                try:
                    await self._bootstrap(symbol)
                except Exception:
                    pass
            return
        try:
            payload = state.apply_message(message)
        except BookSequenceError as exc:
            item.gaps += 1
            self._status(symbol, "SEQUENCE_GAP", exc)
            try:
                await self._bootstrap(symbol)
                item.resnapshots += 1
            except Exception as retry_exc:
                self._status(symbol, "BOOTSTRAP_FAILED", retry_exc)
            return
        except BookPayloadError as exc:
            self._status(symbol, "PAYLOAD_ERROR", exc)
            return
        if payload is not None:
            await self._emit(symbol, payload)

    async def run_once(self):
        from websockets.asyncio.client import connect
        self.acknowledged.clear()
        self.pending = {s: [] for s in self.symbols}
        self.next_retry_at = {s: 0.0 for s in self.symbols}
        token, server = await asyncio.to_thread(self._public_token)
        connect_id = uuid.uuid4().hex
        url = server["endpoint"] + "?" + urllib.parse.urlencode({
            "token": token, "connectId": connect_id,
        })
        async with connect(
            url, open_timeout=10, close_timeout=5, ping_interval=None,
            max_size=4_000_000, max_queue=8192,
        ) as ws:
            self.stats.connections += 1
            welcome = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
            if welcome.get("type") != "welcome":
                raise RuntimeError("kucoin_welcome_missing")
            for index, symbol in enumerate(self.symbols):
                sub_id = f"atlas-sub-{index}"
                await ws.send(json.dumps({
                    "id": sub_id, "type": "subscribe",
                    "topic": f"/contractMarket/level2:{symbol}", "response": True,
                }))
                await asyncio.sleep(0.02)
            # Buffer data while waiting for subscription ACKs and REST snapshots.
            deadline = asyncio.get_running_loop().time() + max(12, len(self.symbols) * 0.15)
            while len(self.acknowledged) < len(self.symbols) and not self.stop.is_set():
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=min(remaining, 1.0))
                except asyncio.TimeoutError:
                    continue
                message = json.loads(raw)
                if message.get("type") == "ack":
                    ack_id = message.get("id", "")
                    try:
                        index = int(ack_id.rsplit("-", 1)[1])
                        if 0 <= index < len(self.symbols):
                            symbol = self.symbols[index]
                            self.acknowledged.add(symbol)
                            self._status(symbol, "SUBSCRIBED")
                    except (ValueError, IndexError):
                        pass
                elif message.get("type") == "message":
                    topic = message.get("topic", "")
                    if topic.startswith("/contractMarket/level2:"):
                        symbol = topic.split(":", 1)[1]
                        if symbol in self.pending:
                            self.pending[symbol].append(message)
            if self.stop.is_set():
                return
            if self.acknowledged != set(self.symbols):
                missing = sorted(set(self.symbols) - self.acknowledged)
                for symbol in missing:
                    self._status(symbol, "SUBSCRIPTION_ACK_TIMEOUT")
                raise TimeoutError(f"kucoin_subscription_ack_incomplete:{len(missing)}")
            results = await asyncio.gather(
                *(self._bootstrap(s) for s in self.symbols if s in self.acknowledged),
                return_exceptions=True,
            )
            for symbol, result in zip([s for s in self.symbols if s in self.acknowledged], results):
                if isinstance(result, Exception):
                    self._status(symbol, "BOOTSTRAP_FAILED", result)
            heartbeat = asyncio.create_task(self._heartbeat(ws))
            try:
                while not self.stop.is_set():
                    raw = await self._recv(ws)
                    if raw is None:
                        continue
                    message = json.loads(raw)
                    if message.get("type") in ("pong", "ack", "welcome"):
                        continue
                    await self._handle(message)
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)