"""Read-only public Bybit USDT perpetual adapter and sequence-safe book session."""
from __future__ import annotations

import asyncio
import json
import random
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from .global_book_state import _BookState, BookSequenceError, BookPayloadError
from .global_perp_ws import _PublicSession


class BybitMarketDataError(RuntimeError):
    pass


class BybitPublicAdapter:
    venue = "bybit"
    BASE_URL = "https://api.bybit.kz"
    timeout = 10.0

    @staticmethod
    def _symbol(symbol):
        value = str(symbol).strip().upper().replace("/", "").replace("-", "")
        if not value.endswith("USDT") or len(value) <= 4:
            raise ValueError("only_usdt_perpetual_symbols_supported")
        return value

    def _get_json(self, path, params):
        url = self.BASE_URL + path + "?" + urlencode(params)
        request = Request(url, headers={
            "Accept": "application/json", "User-Agent": "AtlasEdge/0.3 public-readonly",
        })
        try:
            with urlopen(request, timeout=self.timeout) as response:
                if response.status != 200:
                    raise BybitMarketDataError(f"bybit_http_status:{response.status}")
                payload = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise BybitMarketDataError(f"bybit_public_request_failed:{exc}") from exc
        if not isinstance(payload, dict) or payload.get("retCode") != 0:
            raise BybitMarketDataError(f"bybit_api_error:{payload.get('retCode') if isinstance(payload,dict) else 'invalid'}")
        return payload

    def fetch_contracts(self):
        cursor = None
        result = []
        pages = 0
        while True:
            params = {"category": "linear", "limit": 1000}
            if cursor:
                params["cursor"] = cursor
            payload = self._get_json("/v5/market/instruments-info", params)
            data = payload.get("result") or {}
            rows = data.get("list")
            if not isinstance(rows, list):
                raise BybitMarketDataError("bybit_instruments_list_invalid")
            pages += 1
            for row in rows:
                if (
                    row.get("contractType") == "LinearPerpetual"
                    and row.get("status") == "Trading"
                    and row.get("quoteCoin") == "USDT"
                    and row.get("settleCoin") == "USDT"
                ):
                    result.append({
                        "venue": self.venue,
                        "symbol": self._symbol(row.get("symbol", "")),
                        "market_type": "PERPETUAL",
                        "base": row.get("baseCoin"),
                        "quote": "USDT",
                        "settle": "USDT",
                        "status": row.get("status"),
                        "raw": row,
                    })
            cursor = data.get("nextPageCursor")
            if not cursor:
                break
            if pages >= 20:
                raise BybitMarketDataError("bybit_instrument_pagination_guard")
        unique = {item["symbol"]: item for item in result}
        return sorted(unique.values(), key=lambda item: item["symbol"])

    def fetch_orderbook(self, symbol, limit=50):
        normalized = self._symbol(symbol)
        if not 1 <= int(limit) <= 1000:
            raise ValueError("orderbook_limit_out_of_range")
        return self._get_json("/v5/market/orderbook", {
            "category": "linear", "symbol": normalized, "limit": int(limit),
        })["result"]

    def normalize_orderbook(self, symbol, payload):
        normalized = self._symbol(symbol)
        if not isinstance(payload, dict) or payload.get("s") != normalized:
            raise BybitMarketDataError("bybit_orderbook_symbol_or_schema_mismatch")
        try:
            bids = [[str(x[0]), str(x[1])] for x in payload.get("b", []) if len(x) >= 2 and float(x[1]) > 0]
            asks = [[str(x[0]), str(x[1])] for x in payload.get("a", []) if len(x) >= 2 and float(x[1]) > 0]
            ts = int(payload["ts"])
            update_id = int(payload["u"])
            cross_seq = int(payload["seq"])
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise BybitMarketDataError("bybit_orderbook_fields_invalid") from exc
        if not bids or not asks or float(bids[0][0]) >= float(asks[0][0]):
            raise BybitMarketDataError("bybit_orderbook_empty_or_crossed")
        return {
            "venue": self.venue, "symbol": normalized, "market_type": "PERPETUAL",
            "bids": bids, "asks": asks, "exchange_ts_ms": int(payload.get("cts", ts)),
            "sequence": str(update_id), "cross_sequence": str(cross_seq),
            "snapshot_id": str(update_id), "source": "rest_snapshot",
            "sequence_valid": False,
        }


class BybitBookState(_BookState):
    venue = "bybit"

    def __init__(self, symbol, depth=50):
        super().__init__(symbol, depth)
        self.cross_sequence = None

    def load_snapshot(self, message, source="websocket_snapshot"):
        if not isinstance(message, dict):
            raise BookPayloadError("bybit_snapshot_not_object")
        data = message.get("data", message)
        if not isinstance(data, dict) or data.get("s") != self.symbol:
            raise BookPayloadError("bybit_snapshot_symbol_mismatch")
        try:
            update_id = int(data.get("u", 0))
            cross_seq = int(data.get("seq", 0))
            ts = int(message.get("cts", message.get("ts", data.get("ts", 0))))
        except (TypeError, ValueError) as exc:
            raise BookPayloadError("bybit_snapshot_metadata_invalid") from exc
        if update_id <= 0 or cross_seq <= 0 or ts <= 0:
            raise BookPayloadError("bybit_snapshot_metadata_missing")
        self._load_sides(data.get("b", []), data.get("a", []))
        self.sequence = update_id
        self.cross_sequence = cross_seq
        self.exchange_ts_ms = int(message.get("cts", ts))
        self.available_at_ms = int(message.get("ts", self.exchange_ts_ms))
        self.snapshot_id = str(update_id)
        self.valid = True
        return self.as_payload(source)

    def apply_message(self, message):
        if not isinstance(message, dict) or not message.get("topic", "").startswith("orderbook."):
            raise BookPayloadError("bybit_orderbook_message_invalid")
        data = message.get("data")
        if not isinstance(data, dict) or data.get("s") != self.symbol:
            raise BookPayloadError("bybit_orderbook_data_invalid")
        msg_type = message.get("type")
        try:
            update_id = int(data.get("u", 0))
            cross_seq = int(data.get("seq", 0))
        except (TypeError, ValueError) as exc:
            raise BookPayloadError("bybit_update_sequence_invalid") from exc
        if msg_type == "snapshot":
            return self.load_snapshot(message)
        if msg_type != "delta" or not self.valid or self.sequence is None:
            raise BookSequenceError("bybit_snapshot_required")
        if update_id == 1:
            self.valid = False
            raise BookSequenceError("bybit_update_id_reset_requires_snapshot")
        if update_id <= self.sequence:
            return None
        if update_id != self.sequence + 1:
            self.valid = False
            raise BookSequenceError(
                f"bybit_update_gap:expected={self.sequence + 1}:received={update_id}"
            )
        if self.cross_sequence is not None and cross_seq < self.cross_sequence:
            self.valid = False
            raise BookSequenceError("bybit_cross_sequence_regressed")
        self._apply(self.bids, data.get("b", []))
        self._apply(self.asks, data.get("a", []))
        if not self.bids or not self.asks or max(self.bids) >= min(self.asks):
            self.valid = False
            raise BookPayloadError("bybit_book_invalid_after_delta")
        self.sequence = update_id
        self.cross_sequence = cross_seq
        self.exchange_ts_ms = int(message.get("cts", message.get("ts", 0)))
        self.available_at_ms = int(message.get("ts", self.exchange_ts_ms))
        self._trim()
        return self.as_payload("websocket_incremental")


class BybitPublicWsSession(_PublicSession):
    venue = "bybit"
    ENDPOINT = "wss://stream.bybit.kz/v5/public/linear"

    def __init__(self, symbols, on_book, stop, *, depth=50, **kwargs):
        if depth not in (1, 50, 200, 1000):
            raise ValueError("unsupported_bybit_orderbook_depth")
        if len(symbols) > 50:
            raise ValueError("bybit_shard_limit_50")
        super().__init__(symbols, on_book, stop=stop, **kwargs)
        self.depth = depth
        self.states = {s: BybitBookState(s, depth=depth) for s in symbols}
        self.pending = []

    async def _heartbeat(self, ws):
        while not self.stop.is_set():
            await asyncio.sleep(20)
            await ws.send(json.dumps({"op": "ping"}))

    async def _handle(self, message):
        topic = message.get("topic", "") if isinstance(message, dict) else ""
        if not topic.startswith(f"orderbook.{self.depth}."):
            return
        symbol = topic.rsplit(".", 1)[-1]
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
            self._status(symbol, "PAYLOAD_ERROR", exc)
            return
        if payload is not None:
            await self._emit(symbol, payload)

    async def run_once(self):
        from websockets.asyncio.client import connect
        self.pending.clear()
        async with connect(
            self.ENDPOINT, open_timeout=10, close_timeout=5,
            ping_interval=None, max_size=4_000_000, max_queue=8192,
        ) as ws:
            self.stats.connections += 1
            topics = [f"orderbook.{self.depth}.{symbol}" for symbol in self.symbols]
            for start in range(0, len(topics), 50):
                await ws.send(json.dumps({"op": "subscribe", "args": topics[start:start+50]}))
            deadline = asyncio.get_running_loop().time() + 15
            acked = False
            while not acked and not self.stop.is_set():
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError("bybit_subscription_ack_timeout")
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                message = json.loads(raw)
                if message.get("op") == "subscribe":
                    if message.get("success") is not True:
                        raise RuntimeError(f"bybit_subscription_rejected:{message}")
                    acked = True
                elif message.get("topic", "").startswith("orderbook."):
                    self.pending.append(message)
                elif message.get("op") == "ping":
                    await ws.send(json.dumps({"op": "pong"}))
            if self.stop.is_set():
                return
            if not acked:
                raise RuntimeError("bybit_subscription_ack_missing")
            for message in self.pending:
                await self._handle(message)
            self.pending.clear()
            heartbeat = asyncio.create_task(self._heartbeat(ws))
            try:
                while not self.stop.is_set():
                    raw = await self._recv(ws)
                    if raw is None:
                        continue
                    message = json.loads(raw)
                    if message.get("op") == "ping":
                        await ws.send(json.dumps({"op": "pong"}))
                        continue
                    await self._handle(message)
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)