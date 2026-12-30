from __future__ import annotations
import asyncio, json, random, logging
from collections.abc import Awaitable, Callable
from .centrifugo import NobitexCentrifugoPlan
from .nobitex import NobitexPublicAdapter

logger = logging.getLogger("atlas_edge.nobitex_ws")

class WebSocketProtocolError(RuntimeError): pass

class NobitexOrderbookSession:
    """Public-only Centrifugo session. The caller owns persistence and quality gates."""
    def __init__(self, symbol: str, on_book: Callable[[dict], Awaitable[None]],
                 depth: int = 24, interval_ms: int = 1000, rest=None,
                 connect_timeout: float = 10.0, idle_timeout: float = 45.0):
        self.spec=NobitexCentrifugoPlan.orderbook(symbol,depth,interval_ms)
        self.symbol=symbol
        self.on_book=on_book
        self.rest=rest or NobitexPublicAdapter()
        self.connect_timeout=connect_timeout
        self.idle_timeout=idle_timeout
        self._last_update_ms=0

    async def run_once(self):
        try:
            from websockets import connect
        except ImportError as exc:
            raise RuntimeError("optional_dependency_missing:websockets>=12") from exc
        async with connect(self.spec.endpoint, open_timeout=self.connect_timeout,
                           ping_interval=None,
                           close_timeout=5, max_size=2_000_000) as ws:
            await ws.send(json.dumps({"id":1,"connect":{"name":"atlas-edge","version":"0.1.0"}}))
            await self._await_ack(ws,1)
            await ws.send(json.dumps({"id":2,"subscribe":{"channel":self.spec.channel}}))
            await self._await_ack(ws,2)
            # Subscribe first, then take REST snapshot; queued WS frames are compared
            # by exchange lastUpdate to prevent an older frame overwriting the snapshot.
            raw=await asyncio.to_thread(self.rest.fetch_orderbook,self.symbol)
            snapshot=self.rest.normalize_orderbook(self.symbol,raw)
            self._last_update_ms=snapshot["last_update_ms"]
            await self.on_book({"source":"rest_snapshot","market_type":"UNKNOWN",
                                 "is_snapshot":True,**snapshot})
            while True:
                message=json.loads(await asyncio.wait_for(ws.recv(),timeout=self.idle_timeout))
                if not message:
                    await ws.send("{}")
                    continue
                if "ping" in message:
                    await ws.send(json.dumps({"pong":{}}))
                    continue
                push=message.get("push",{})
                pub=push.get("pub")
                if not pub:
                    continue
                channel=push.get("channel")
                if channel != self.spec.channel:
                    continue
                payload=pub.get("data",{})
                normalized=self.rest.normalize_orderbook(self.symbol,payload)
                ts=normalized["last_update_ms"]
                if ts <= self._last_update_ms:
                    continue
                self._last_update_ms=ts
                await self.on_book({"source":"centrifugo:"+channel,
                    "market_type":"UNKNOWN","is_snapshot":False,**normalized})

    async def _await_ack(self,ws,request_id):
        while True:
            raw=await asyncio.wait_for(ws.recv(),timeout=self.connect_timeout)
            response=json.loads(raw)
            if not response:
                await ws.send("{}")
                continue
            if "ping" in response:
                await ws.send(json.dumps({"pong":{}}))
                continue
            if response.get("id") != request_id:
                raise WebSocketProtocolError("unexpected_centrifugo_ack")
            if response.get("error"):
                raise WebSocketProtocolError("centrifugo_command_rejected")
            return

    async def run_forever(self, stop: asyncio.Event):
        delay=1.0
        while not stop.is_set():
            try:
                await self.run_once()
                delay=1.0
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("nobitex_public_ws_session_failed")
                if stop.is_set(): break
                await asyncio.sleep(min(30.0,delay)*random.uniform(0.8,1.2))
                delay=min(30.0,delay*2)