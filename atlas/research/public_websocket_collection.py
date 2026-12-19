"""Reconnectable, read-only WebSocket collection for public trade streams."""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from atlas.market_data.public_websocket_protocols import (
    BitgetUsdtFuturesWebSocketProtocol,
    BybitLinearWebSocketProtocol,
    PublicWebSocketProtocolError,
)
from atlas.market_data.trade_journal import TradeJournal


class PublicWebSocketCollectionError(RuntimeError):
    """Raised when a public market-data stream cannot be collected safely."""


class PublicTradeWebSocketCollector:
    """Collect and journal public trades; no private channels or order methods.

    The connector is injectable for deterministic tests. A disconnected stream is
    never represented as healthy; reconnects are bounded by backoff and observable
    through the returned counters. Raw observations are journaled before reporting.
    """

    def __init__(
        self,
        *,
        protocol: BybitLinearWebSocketProtocol | BitgetUsdtFuturesWebSocketProtocol,
        journal: TradeJournal,
        connect: Callable[..., Any] | None = None,
        heartbeat_seconds: float = 20.0,
        receive_timeout_seconds: float = 35.0,
        reconnect_initial_seconds: float = 1.0,
        reconnect_max_seconds: float = 30.0,
        random_uniform: Callable[[float, float], float] = random.uniform,
    ) -> None:
        if heartbeat_seconds <= 0 or receive_timeout_seconds <= heartbeat_seconds:
            raise ValueError("receive timeout must exceed a positive heartbeat interval")
        if reconnect_initial_seconds <= 0 or reconnect_max_seconds < reconnect_initial_seconds:
            raise ValueError("invalid reconnect backoff bounds")
        self.protocol = protocol
        self.journal = journal
        self._connect = connect
        self.heartbeat_seconds = heartbeat_seconds
        self.receive_timeout_seconds = receive_timeout_seconds
        self.reconnect_initial_seconds = reconnect_initial_seconds
        self.reconnect_max_seconds = reconnect_max_seconds
        self._random_uniform = random_uniform

    @staticmethod
    def _heartbeat(protocol: object) -> str:
        if isinstance(protocol, BybitLinearWebSocketProtocol):
            return json.dumps({"op": "ping"})
        if isinstance(protocol, BitgetUsdtFuturesWebSocketProtocol):
            return "ping"
        raise PublicWebSocketProtocolError("unsupported public WebSocket protocol")

    @staticmethod
    async def _receive_or_stop(websocket: Any, stop_event: asyncio.Event, timeout: float):
        """Wait for a message, shutdown, or heartbeat deadline without leaking tasks."""
        receive_task = asyncio.create_task(websocket.recv())
        stop_task = asyncio.create_task(stop_event.wait())
        done, _ = await asyncio.wait(
            {receive_task, stop_task},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if stop_task in done:
            receive_task.cancel()
            await asyncio.gather(receive_task, return_exceptions=True)
            return None, True, False
        stop_task.cancel()
        await asyncio.gather(stop_task, return_exceptions=True)
        if receive_task in done:
            return receive_task.result(), False, True
        receive_task.cancel()
        await asyncio.gather(receive_task, return_exceptions=True)
        return None, False, False

    async def run(
        self,
        symbol: str,
        *,
        stop_event: asyncio.Event,
        max_reconnects: int | None = None,
        on_status: Callable[[dict[str, Any]], Any] | None = None,
    ) -> dict[str, Any]:
        """Run until stopped; max_reconnects=0 allows one connection attempt."""
        if max_reconnects is not None and (
            isinstance(max_reconnects, bool)
            or not isinstance(max_reconnects, int)
            or max_reconnects < 0
        ):
            raise ValueError("max_reconnects must be a non-negative integer or None")
        if self._connect is None:
            try:
                from websockets import connect
            except ImportError as exc:
                raise PublicWebSocketCollectionError(
                    "Install the 'websockets' dependency to run public WebSocket collection"
                ) from exc
            connector = connect
        else:
            connector = self._connect

        normalized = symbol.strip().upper()
        subscription = self.protocol.subscriptions(normalized)
        heartbeat = self._heartbeat(self.protocol)
        reconnects = 0
        connections = 0
        messages = 0
        inserted = 0
        blocked_batches = 0
        last_error: str | None = None
        last_integrity_errors: list[str] = []
        last_integrity_warnings: list[str] = []
        delay = self.reconnect_initial_seconds

        async def status(state: str, **extra: Any) -> None:
            if on_status is None:
                return
            value = {"state": state, "connections": connections, "reconnects": reconnects, **extra}
            returned = on_status(value)
            if asyncio.iscoroutine(returned):
                await returned

        while not stop_event.is_set():
            if max_reconnects is not None and reconnects > max_reconnects:
                break
            try:
                async with connector(
                    self.protocol.endpoint,
                    ping_interval=20,
                    ping_timeout=20,
                    close_timeout=5,
                ) as websocket:
                    connections += 1
                    await websocket.send(json.dumps(subscription))
                    await status("CONNECTED", symbol=normalized)
                    delay = self.reconnect_initial_seconds
                    last_received = time.monotonic()
                    while not stop_event.is_set():
                        idle_seconds = time.monotonic() - last_received
                        if idle_seconds >= self.receive_timeout_seconds:
                            raise TimeoutError("public WebSocket receive timeout exceeded")
                        wait_seconds = min(
                            self.heartbeat_seconds,
                            self.receive_timeout_seconds - idle_seconds,
                        )
                        raw, stopping, received = await self._receive_or_stop(
                            websocket, stop_event, wait_seconds
                        )
                        if stopping:
                            break
                        if not received:
                            await websocket.send(heartbeat)
                            await status("HEARTBEAT_SENT", symbol=normalized)
                            continue
                        last_received = time.monotonic()
                        if raw == "pong" or raw == "ping":
                            if raw == "ping":
                                await websocket.send("pong")
                            continue
                        try:
                            message = json.loads(raw)
                        except (TypeError, json.JSONDecodeError) as exc:
                            raise PublicWebSocketProtocolError(
                                "WebSocket payload is not valid JSON"
                            ) from exc
                        if not isinstance(message, dict):
                            raise PublicWebSocketProtocolError(
                                "WebSocket JSON message must be an object"
                            )
                        if message.get("op") == "ping":
                            await websocket.send(json.dumps({"op": "pong"}))
                            continue
                        trades = self.protocol.parse_trades(
                            message,
                            received_at=datetime.now(UTC),
                            processed_at=datetime.now(UTC),
                        )
                        if not trades:
                            continue
                        audit = self.journal.append_batch(
                            trades,
                            as_of=datetime.now(UTC),
                            max_event_age_seconds=30.0,
                            max_future_skew_seconds=5.0,
                            sequence_guaranteed=False,
                        )
                        messages += 1
                        inserted += audit.inserted
                        last_integrity_errors = list(audit.audit.errors)
                        last_integrity_warnings = list(audit.audit.warnings)
                        if not audit.audit.pit_eligible:
                            blocked_batches += 1
                        await status(
                            "STREAMING",
                            symbol=normalized,
                            message_count=messages,
                            inserted=inserted,
                            last_integrity_state=audit.audit.state,
                            last_integrity_errors=last_integrity_errors,
                            last_integrity_warnings=last_integrity_warnings,
                        )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                await status("DISCONNECTED", error=last_error)
                if stop_event.is_set():
                    break
                if max_reconnects is not None and reconnects >= max_reconnects:
                    break
                reconnects += 1
                jittered = self._random_uniform(0.8, 1.2)
                try:
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=min(self.reconnect_max_seconds, delay) * jittered,
                    )
                except TimeoutError:
                    pass
                delay = min(self.reconnect_max_seconds, delay * 2)

        final_state = (
            "STOPPED"
            if stop_event.is_set()
            else ("RECONNECT_LIMIT_REACHED" if last_error else "COMPLETED")
        )
        return {
            "state": final_state,
            "symbol": normalized,
            "connections": connections,
            "reconnects": reconnects,
            "messages": messages,
            "inserted": inserted,
            "blocked_batches": blocked_batches,
            "last_integrity_errors": last_integrity_errors,
            "last_integrity_warnings": last_integrity_warnings,
            "last_error": last_error,
        }
