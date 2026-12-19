"""Strict parsers for documented public market-data WebSocket protocols.

No authentication, account channel, order-entry endpoint, or order submission exists here.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from atlas.market_data.trade_adapter_utils import build_trade_observation
from atlas.market_data.trade_integrity import TradeObservation


class PublicWebSocketProtocolError(ValueError):
    """Raised when an exchange WebSocket message violates its documented schema."""


@dataclass(frozen=True, slots=True)
class OrderBookStreamEvent:
    source: str
    instrument: str
    kind: str
    event_time: datetime
    received_at: datetime
    processed_at: datetime
    timestamp_precision: str
    source_clock: str
    update_id: int
    cross_sequence: int | None
    bids: tuple[tuple[str, str], ...]
    asks: tuple[tuple[str, str], ...]
    raw_payload: dict[str, Any]
    raw_payload_hash: str


def _integer(value: Any, label: str, *, minimum: int = 1) -> int:
    if isinstance(value, bool):
        raise PublicWebSocketProtocolError(f"{label} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise PublicWebSocketProtocolError(f"{label} must be an integer") from exc
    if parsed < minimum:
        raise PublicWebSocketProtocolError(f"{label} is outside the permitted range")
    return parsed


def _levels(value: Any, label: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list):
        raise PublicWebSocketProtocolError(f"{label} must be an array")
    result = []
    for index, row in enumerate(value):
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            raise PublicWebSocketProtocolError(f"{label}[{index}] must be [price, size]")
        result.append((str(row[0]), str(row[1])))
    return tuple(result)


def _digest(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class BybitLinearWebSocketProtocol:
    """Bybit V5 public linear protocol.

    References:
    - https://bybit-exchange.github.io/docs/v5/websocket/public/trade
    - https://bybit-exchange.github.io/docs/v5/websocket/public/orderbook
    """

    endpoint = "wss://stream.bybit.com/v5/public/linear"

    @staticmethod
    def subscriptions(symbol: str, *, orderbook_depth: int = 50) -> dict[str, Any]:
        normalized = symbol.strip().upper()
        if not normalized or not normalized.isalnum():
            raise ValueError("symbol must be alphanumeric")
        if orderbook_depth not in {1, 50, 200, 1000}:
            raise ValueError("unsupported Bybit linear orderbook depth")
        return {
            "op": "subscribe",
            "args": [f"publicTrade.{normalized}", f"orderbook.{orderbook_depth}.{normalized}"],
        }

    @staticmethod
    def parse_trades(
        message: dict[str, Any],
        *,
        received_at: datetime | None = None,
        processed_at: datetime | None = None,
    ) -> tuple[TradeObservation, ...]:
        if not isinstance(message, dict):
            raise PublicWebSocketProtocolError("Bybit WebSocket message must be an object")
        topic = str(message.get("topic", ""))
        # The same subscription carries publicTrade, orderbook and control/ack messages.
        if topic.startswith("orderbook.") or message.get("op") in {"subscribe", "pong"}:
            return ()
        if not topic.startswith("publicTrade."):
            raise PublicWebSocketProtocolError(
                "message is not a recognized Bybit public stream event"
            )
        rows = message.get("data")
        if not isinstance(rows, list) or not rows:
            raise PublicWebSocketProtocolError("Bybit publicTrade data must be a non-empty array")
        now = datetime.now(UTC)
        received = received_at or now
        processed = processed_at or datetime.now(UTC)
        result = []
        try:
            for row in rows:
                if not isinstance(row, dict):
                    raise PublicWebSocketProtocolError("Bybit trade row must be an object")
                symbol = str(row.get("s", "")).upper()
                result.append(
                    build_trade_observation(
                        source="bybit",
                        instrument=symbol,
                        channel="ws_public_trades",
                        row=row,
                        trade_id=row.get("i"),
                        event_time_ms=row.get("T"),
                        price=row.get("p"),
                        quantity=row.get("v"),
                        side=row.get("S"),
                        received_at=received,
                        processed_at=processed,
                        source_clock="BYBIT_PUBLIC_TRADE_T",
                    )
                )
        except (ValueError, TypeError) as exc:
            if isinstance(exc, PublicWebSocketProtocolError):
                raise
            raise PublicWebSocketProtocolError(f"invalid Bybit public trade: {exc}") from exc
        return tuple(result)

    @staticmethod
    def parse_orderbook(
        message: dict[str, Any],
        *,
        received_at: datetime | None = None,
        processed_at: datetime | None = None,
    ) -> OrderBookStreamEvent:
        if not isinstance(message, dict) or not str(message.get("topic", "")).startswith(
            "orderbook."
        ):
            raise PublicWebSocketProtocolError("message is not a Bybit orderbook event")
        kind = message.get("type")
        if kind not in {"snapshot", "delta"}:
            raise PublicWebSocketProtocolError("Bybit orderbook type must be snapshot or delta")
        data = message.get("data")
        if not isinstance(data, dict):
            raise PublicWebSocketProtocolError("Bybit orderbook data must be an object")
        symbol = str(data.get("s", "")).upper()
        if not symbol:
            raise PublicWebSocketProtocolError("Bybit orderbook symbol is missing")
        event_ms = _integer(message.get("cts"), "Bybit matching-engine cts")
        update_id = _integer(data.get("u"), "Bybit orderbook update id", minimum=0)
        cross_sequence = data.get("seq")
        if cross_sequence is not None:
            cross_sequence = _integer(cross_sequence, "Bybit cross sequence", minimum=0)
        now = datetime.now(UTC)
        return OrderBookStreamEvent(
            source="bybit",
            instrument=symbol,
            kind=kind.upper(),
            event_time=datetime.fromtimestamp(event_ms / 1000, tz=UTC),
            received_at=received_at or now,
            processed_at=processed_at or datetime.now(UTC),
            timestamp_precision="ms",
            source_clock="BYBIT_ORDERBOOK_CTS",
            update_id=update_id,
            cross_sequence=cross_sequence,
            bids=_levels(data.get("b", []), "bids"),
            asks=_levels(data.get("a", []), "asks"),
            raw_payload=dict(message),
            raw_payload_hash=_digest(message),
        )


class BitgetUsdtFuturesWebSocketProtocol:
    """Bitget V3 public USDT-futures publicTrade protocol.

    The parser deliberately does not infer a sequence guarantee: this channel's
    trade payload does not document a contiguous stream sequence.
    Reference: https://www.bitget.com/docs/uta/quick-start
    """

    endpoint = "wss://ws.bitget.com/v3/ws/public"

    @staticmethod
    def subscriptions(symbol: str) -> dict[str, Any]:
        normalized = symbol.strip().upper().replace("/", "").replace("-", "")
        if not normalized.endswith("USDT") or not normalized[:-4].isalnum():
            raise ValueError("symbol must be a USDT futures symbol")
        return {
            "op": "subscribe",
            "args": [{"instType": "usdt-futures", "topic": "publicTrade", "symbol": normalized}],
        }

    @staticmethod
    def parse_trades(
        message: dict[str, Any],
        *,
        received_at: datetime | None = None,
        processed_at: datetime | None = None,
    ) -> tuple[TradeObservation, ...]:
        if not isinstance(message, dict):
            raise PublicWebSocketProtocolError("Bitget message must be an object")
        if message.get("event") in {"subscribe", "unsubscribe"}:
            return ()
        if message.get("event") == "error":
            raise PublicWebSocketProtocolError(
                f"Bitget subscription error: {message.get('code')} {message.get('msg')}"
            )
        arg = message.get("arg")
        if not isinstance(arg, dict) or arg.get("topic") != "publicTrade":
            raise PublicWebSocketProtocolError("message is not a Bitget publicTrade event")
        symbol = str(arg.get("symbol", "")).upper()
        if not symbol:
            raise PublicWebSocketProtocolError("Bitget trade symbol is missing")
        rows = message.get("data")
        if not isinstance(rows, list):
            raise PublicWebSocketProtocolError("Bitget publicTrade data must be an array")
        now = datetime.now(UTC)
        received = received_at or now
        processed = processed_at or datetime.now(UTC)
        result = []
        try:
            for row in rows:
                if not isinstance(row, dict):
                    raise PublicWebSocketProtocolError("Bitget trade row must be an object")
                result.append(
                    build_trade_observation(
                        source="bitget",
                        instrument=symbol,
                        channel="ws_public_trades",
                        row=row,
                        trade_id=row.get("i"),
                        event_time_ms=row.get("T"),
                        price=row.get("p"),
                        quantity=row.get("v"),
                        side=row.get("S"),
                        received_at=received,
                        processed_at=processed,
                        source_clock="BITGET_PUBLIC_TRADE_T",
                    )
                )
        except (ValueError, TypeError) as exc:
            if isinstance(exc, PublicWebSocketProtocolError):
                raise
            raise PublicWebSocketProtocolError(f"invalid Bitget public trade: {exc}") from exc
        return tuple(result)
