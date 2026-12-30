from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import random
import signal
import time
import urllib.request
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from .adapters.centrifugo import NobitexCentrifugoPlan
from .domain import EventKind, MarketEvent, MarketType, utc_now
from .storage import EventStore

LOG = logging.getLogger("atlas_edge.nobitex_margin")
BASE_URL = "https://apiv2.nobitex.ir"
DEFAULT_SYMBOLS = ("BTCUSDT", "ETHUSDT", "ZECUSDT", "SOLUSDT", "XRPUSDT", "NEARUSDT")


def fetch_json(path: str) -> dict:
    req = urllib.request.Request(
        BASE_URL + path,
        headers={"Accept": "application/json", "User-Agent": "AtlasEdgeMarginCollector/1.0"},
    )
    with urllib.request.urlopen(req, timeout=12) as response:
        if response.status != 200:
            raise RuntimeError(f"nobitex_http_{response.status}")
        data = json.loads(response.read(4_000_000))
    if not isinstance(data, dict) or data.get("status") != "ok":
        raise RuntimeError("nobitex_response_not_ok")
    return data


def iso_ms(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC).isoformat(timespec="milliseconds")


def decode_ws_messages(raw) -> list[dict]:
    """Decode one or more concatenated JSON objects from a WebSocket frame."""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    if not isinstance(raw, str):
        raise TypeError("websocket_frame_must_be_text_or_bytes")
    decoder = json.JSONDecoder()
    messages = []
    position = 0
    while position < len(raw):
        while position < len(raw) and raw[position].isspace():
            position += 1
        if position >= len(raw):
            break
        message, end = decoder.raw_decode(raw, position)
        if not isinstance(message, dict):
            raise TypeError("websocket_json_message_must_be_object")
        messages.append(message)
        position = end
    if not messages:
        raise ValueError("websocket_frame_contains_no_json_messages")
    return messages


def is_centrifugo_ping(message: dict) -> bool:
    """Centrifugo JSON heartbeat is an empty object; retain legacy ping marker support."""
    return not message or "ping" in message


def dec(value) -> Decimal:
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("non_finite_decimal")
    return result


def spread_bps(best_bid, best_ask):
    bid, ask = dec(best_bid), dec(best_ask)
    if bid <= 0 or ask <= bid:
        return None
    return str((ask - bid) / ((ask + bid) / 2) * Decimal(10000))


class NobitexMarginCollector:
    """Public-only Nobitex Margin market-data collector. No account or order endpoints."""

    def __init__(
        self,
        database,
        symbols=DEFAULT_SYMBOLS,
        orderbook_interval=10,
        trade_interval=30,
        stats_interval=30,
        metadata_interval=300,
        max_orderbook_age_ms=15000,
        max_trade_age_ms=120000,
    ):
        self.store = EventStore(database)
        self.symbols = tuple(dict.fromkeys(s.strip().upper() for s in symbols if s.strip()))
        self.orderbook_interval = max(5, int(orderbook_interval))
        self.trade_interval = max(15, int(trade_interval))
        self.stats_interval = max(15, int(stats_interval))
        self.metadata_interval = max(60, int(metadata_interval))
        self.max_orderbook_age_ms = int(max_orderbook_age_ms)
        self.max_trade_age_ms = int(max_trade_age_ms)
        self.markets = {}
        self.pools = {}
        self.stats = {}
        self.stats_observed_at = None
        self.metadata_hashes = {}
        self.stop = asyncio.Event()
        self.counters = {
            "orderbooks": 0,
            "trades": 0,
            "metadata": 0,
            "duplicates": 0,
            "rejected": 0,
        }
        self.last_trade_ms = {}
        self.trade_ws_connected = False

    async def get(self, path):
        return await asyncio.to_thread(fetch_json, path)

    async def refresh_metadata(self):
        market_data, pool_data = await asyncio.gather(
            self.get("/margin/markets/list"), self.get("/liquidity-pools/list")
        )
        self.markets = market_data.get("markets", {})
        self.pools = pool_data.get("pools", {})
        observed = utc_now()
        now_ms = int(time.time() * 1000)
        events = []
        for symbol in self.symbols:
            base = symbol[:-4].lower() if symbol.endswith("USDT") else symbol.lower()
            market = self.markets.get(symbol)
            pool = self.pools.get(base)
            body = {
                "schema": "atlas.nobitex.margin_market.v1",
                "venue": "nobitex",
                "symbol": symbol,
                "market_type": "MARGIN",
                "margin_market_found": market is not None,
                "buy_enabled": bool(market and market.get("buyEnabled")),
                "sell_enabled": bool(market and market.get("sellEnabled")),
                "public_max_leverage": market.get("maxLeverage") if market else None,
                "position_fee_rate": market.get("positionFeeRate") if market else None,
                "pool": pool,
                "user_specific_delegation_limits": "not_requested_private_auth_required",
                "timestamp_semantics": "collector_observation",
            }
            digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
            # Emit a periodic point-in-time instrument snapshot even when unchanged.
            # ACKed transfer batches are purged from the edge outbox; hash-only
            # suppression would otherwise permanently remove unchanged symbols
            # from future transfer selections until their metadata changes.
            self.metadata_hashes[symbol] = digest
            events.append(
                MarketEvent.create(
                    "nobitex",
                    symbol,
                    MarketType.MARGIN,
                    EventKind.INSTRUMENT,
                    body,
                    now_ms,
                    source="nobitex.rest.public_margin_metadata.v1",
                    observed_at=observed,
                    available_at=observed,
                    received_at=observed,
                    raw_payload={"symbol": symbol, "market": market, "pool": pool},
                )
            )
            if market is None or not market.get("buyEnabled") or not market.get("sellEnabled"):
                LOG.warning("margin_market_not_fully_enabled symbol=%s market=%s", symbol, market)
        if events:
            results = await asyncio.to_thread(self.store.append_many, events, 30000)
            self.counters["metadata"] += sum(1 for x in results if x["accepted"])
            self.counters["duplicates"] += sum(1 for x in results if x["duplicate"])
        LOG.info(
            "NOBITEX_MARGIN_METADATA symbols=%d enabled=%d pools=%d",
            len(self.symbols),
            sum(
                1
                for s in self.symbols
                if (
                    self.markets.get(s, {}).get("buyEnabled")
                    and self.markets.get(s, {}).get("sellEnabled")
                )
            ),
            len(self.pools),
        )

    async def refresh_stats(self):
        data = await self.get("/market/stats")
        self.stats = data.get("stats", {})
        self.stats_observed_at = utc_now()

    async def poll_orderbooks(self):
        data = await self.get("/v3/orderbook/all")
        received = utc_now()
        now_ms = int(time.time() * 1000)
        events = []
        health = []
        for symbol in self.symbols:
            raw = data.get(symbol)
            if not isinstance(raw, dict):
                LOG.warning("nobitex_orderbook_missing symbol=%s", symbol)
                health.append(
                    {
                        "venue": "nobitex",
                        "symbol": symbol,
                        "market_type": "MARGIN",
                        "status": "MISSING",
                        "messages": 1,
                        "accepted": 0,
                        "gaps": 1,
                        "last_error": "orderbook_missing",
                    }
                )
                continue
            try:
                if not all(k in raw for k in ("bids", "asks", "lastUpdate")):
                    raise ValueError("orderbook_schema_mismatch")
                ts = int(raw["lastUpdate"])
                age = now_ms - ts
                if age < -1000 or age > self.max_orderbook_age_ms:
                    raise ValueError(f"orderbook_stale_or_future:{age}")
                bids = raw["bids"][:5]
                asks = raw["asks"][:5]
                if not bids or not asks:
                    raise ValueError("empty_orderbook_side")
                bid, ask = dec(bids[0][0]), dec(asks[0][0])
                if bid <= 0 or ask <= bid:
                    raise ValueError("crossed_or_invalid_top_of_book")
                base = symbol[:-4].lower()
                stats = self.stats.get(base + "-usdt")
                stats_age = (
                    (
                        datetime.now(UTC) - datetime.fromisoformat(self.stats_observed_at)
                    ).total_seconds()
                    if self.stats_observed_at
                    else 999999
                )
                stats_payload = None
                if stats and stats_age <= 90:
                    stats_payload = {
                        "volume_quote_24h": stats.get("volumeDst"),
                        "volume_base_24h": stats.get("volumeSrc"),
                        "day_change_pct": stats.get("dayChange"),
                        "day_high": stats.get("dayHigh"),
                        "day_low": stats.get("dayLow"),
                        "best_buy": stats.get("bestBuy"),
                        "best_sell": stats.get("bestSell"),
                        "mark": stats.get("mark"),
                        "spread_bps_from_stats": spread_bps(
                            stats.get("bestBuy"), stats.get("bestSell")
                        ),
                        "observed_at": self.stats_observed_at,
                    }
                payload = {
                    "schema": "atlas.nobitex.margin_orderbook.v1",
                    "venue": "nobitex",
                    "symbol": symbol,
                    "market_type": "MARGIN",
                    "bids": bids,
                    "asks": asks,
                    "depth_levels": 5,
                    "last_update_ms": ts,
                    "last_trade_price": raw.get("lastTradePrice"),
                    "spread_bps": spread_bps(bid, ask),
                    "stats_24h": stats_payload,
                    "margin_market": self.markets.get(symbol),
                    "pool_snapshot": self.pools.get(base),
                }
                events.append(
                    MarketEvent.create(
                        "nobitex",
                        symbol,
                        MarketType.MARGIN,
                        EventKind.ORDERBOOK,
                        payload,
                        ts,
                        source="nobitex.rest.orderbook_all.v3",
                        sequence=str(ts),
                        snapshot_id=f"nobitex-margin-{symbol}-{ts}",
                        observed_at=iso_ms(ts),
                        available_at=received,
                        received_at=received,
                        raw_payload=raw,
                    )
                )
                health.append(
                    {
                        "venue": "nobitex",
                        "symbol": symbol,
                        "market_type": "MARGIN",
                        "status": "ACTIVE",
                        "messages": 1,
                        "accepted": 1,
                        "gaps": 0,
                        "last_event_ms": ts,
                        "last_error": None,
                    }
                )
            except Exception as exc:  # noqa: BLE001 - isolate a bad symbol without stopping the six-symbol poll.
                LOG.warning("nobitex_orderbook_rejected symbol=%s error=%s", symbol, exc)
                health.append(
                    {
                        "venue": "nobitex",
                        "symbol": symbol,
                        "market_type": "MARGIN",
                        "status": "STALE",
                        "messages": 1,
                        "accepted": 0,
                        "gaps": 1,
                        "last_error": str(exc)[:240],
                    }
                )
        if events:
            results = await asyncio.to_thread(
                self.store.append_many, events, self.max_orderbook_age_ms
            )
            self.counters["orderbooks"] += sum(1 for x in results if x["accepted"])
            self.counters["duplicates"] += sum(1 for x in results if x["duplicate"])
            self.counters["rejected"] += sum(
                1 for x in results if not x["accepted"] and not x["duplicate"]
            )
        await asyncio.to_thread(self.store.upsert_symbol_health, health)

    def _build_trade_event(self, symbol, row, received):
        try:
            ts = int(row["time"])
            now_ms = int(time.time() * 1000)
            age = now_ms - ts
            if age < -1000 or age > self.max_trade_age_ms:
                return None
            side = str(row.get("type", "")).lower()
            if side not in ("buy", "sell"):
                return None
            volume = dec(row.get("volume", "0"))
            price = dec(row.get("price", "0"))
            if volume <= 0 or price <= 0:
                return None
            price_s = format(price.normalize(), "f")
            volume_s = format(volume.normalize(), "f")
            trade_id = str(row.get("id") or f"{ts}:{side}:{price_s}:{volume_s}")
            payload = {
                "schema": "atlas.nobitex.margin_trade.v1",
                "venue": "nobitex",
                "symbol": symbol,
                "market_type": "MARGIN",
                "trade_id": trade_id,
                "side": side,
                "price": price_s,
                "volume_base": volume_s,
            }
            return MarketEvent.create(
                "nobitex",
                symbol,
                MarketType.MARGIN,
                EventKind.TRADE,
                payload,
                ts,
                source="nobitex.public.trades.v1",
                sequence=trade_id,
                observed_at=iso_ms(ts),
                available_at=received,
                received_at=received,
                raw_payload=row,
            )
        except (KeyError, ValueError, InvalidOperation, TypeError):
            return None

    async def _trades_for_symbol(self, symbol, semaphore):
        async with semaphore:
            data = await self.get("/v2/trades/" + symbol)
        received = utc_now()
        return [
            event
            for row in data.get("trades", [])
            if (event := self._build_trade_event(symbol, row, received)) is not None
        ]

    async def _update_trade_health(self, symbols=None, status_override=None, error=None):
        targets = tuple(symbols or self.symbols)
        now_ms = int(time.time() * 1000)
        connection_status = status_override or (
            "SUBSCRIBED" if self.trade_ws_connected else "RECONNECTING"
        )
        rows = []
        for symbol in targets:
            last = self.last_trade_ms.get(symbol)
            status = (
                "ACTIVE" if last and now_ms - last <= self.max_trade_age_ms else connection_status
            )
            rows.append(
                {
                    "venue": "nobitex",
                    "symbol": symbol,
                    "market_type": "MARGIN_TRADES",
                    "status": status,
                    "messages": 1,
                    "accepted": 1 if last else 0,
                    "gaps": 0 if self.trade_ws_connected else 1,
                    "last_event_ms": last,
                    "last_error": error,
                }
            )
        await asyncio.to_thread(self.store.upsert_symbol_health, rows)

    async def _handle_trade_ws_message(self, message):
        if "ping" in message:
            return False
        push = message.get("push", {})
        channel = push.get("channel", "")
        prefix = "public:trades-"
        if not channel.startswith(prefix):
            return False
        symbol = channel[len(prefix) :]
        if symbol not in self.symbols:
            return False
        row = push.get("pub", {}).get("data", {})
        event = self._build_trade_event(symbol, row, utc_now())
        if event is None:
            return False
        stored = await asyncio.to_thread(self.store.append_many, [event], self.max_trade_age_ms)
        result = stored[0]
        if result["accepted"]:
            self.counters["trades"] += 1
        elif result["duplicate"]:
            self.counters["duplicates"] += 1
        else:
            self.counters["rejected"] += 1
        self.last_trade_ms[symbol] = max(
            self.last_trade_ms.get(symbol, 0), event.exchange_ts_ms or 0
        )
        await self._update_trade_health((symbol,))
        return True

    async def _await_ws_ack(self, ws, request_id):
        while True:
            raw = await asyncio.wait_for(ws.recv(), timeout=12)
            acknowledged = False
            for message in decode_ws_messages(raw):
                if is_centrifugo_ping(message):
                    await ws.send("{}")
                    continue
                if message.get("id") == request_id:
                    if message.get("error"):
                        raise RuntimeError("centrifugo_command_rejected:" + str(request_id))
                    acknowledged = True
                    continue
                await self._handle_trade_ws_message(message)
            if acknowledged:
                return

    async def run_trade_ws(self):
        try:
            from websockets import connect
        except ImportError as exc:
            raise RuntimeError("optional_dependency_missing:websockets>=12") from exc
        specs = {symbol: NobitexCentrifugoPlan.trades(symbol) for symbol in self.symbols}
        delay = 1.0
        while not self.stop.is_set():
            self.trade_ws_connected = False
            await self._update_trade_health(status_override="RECONNECTING")
            try:
                async with connect(
                    NobitexCentrifugoPlan.ENDPOINT,
                    open_timeout=10,
                    ping_interval=None,
                    close_timeout=5,
                    max_size=2_000_000,
                ) as ws:
                    await ws.send(
                        json.dumps({"id": 1, "connect": {"name": "atlas-margin", "version": "1.0"}})
                    )
                    await self._await_ws_ack(ws, 1)
                    pending = {}
                    for request_id, symbol in enumerate(self.symbols, start=2):
                        pending[request_id] = symbol
                        await ws.send(
                            json.dumps(
                                {"id": request_id, "subscribe": {"channel": specs[symbol].channel}}
                            )
                        )
                    while pending:
                        raw = await asyncio.wait_for(ws.recv(), timeout=12)
                        for message in decode_ws_messages(raw):
                            if is_centrifugo_ping(message):
                                await ws.send("{}")
                                continue
                            request_id = message.get("id")
                            if request_id in pending:
                                if message.get("error"):
                                    raise RuntimeError(
                                        "trade_subscription_rejected:" + pending[request_id]
                                    )
                                pending.pop(request_id)
                            else:
                                await self._handle_trade_ws_message(message)
                    self.trade_ws_connected = True
                    await self._update_trade_health(status_override="SUBSCRIBED")
                    LOG.info("NOBITEX_TRADE_WS_SUBSCRIBED channels=%d", len(specs))
                    delay = 1.0
                    last_heartbeat = time.monotonic()
                    while not self.stop.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=5)
                        except TimeoutError:
                            message = None
                        else:
                            for message in decode_ws_messages(raw):
                                if is_centrifugo_ping(message):
                                    await ws.send("{}")
                                else:
                                    await self._handle_trade_ws_message(message)
                        if time.monotonic() - last_heartbeat >= 30:
                            await self._update_trade_health()
                            last_heartbeat = time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.trade_ws_connected = False
                LOG.exception("NOBITEX_TRADE_WS_RECONNECT")
                await self._update_trade_health(
                    status_override="RECONNECTING", error=str(exc)[:240]
                )
                if self.stop.is_set():
                    break
                await asyncio.sleep(min(30.0, delay) * random.uniform(0.8, 1.2))
                delay = min(30.0, delay * 2)

    async def poll_trades(self):
        semaphore = asyncio.Semaphore(3)
        results = await asyncio.gather(
            *(self._trades_for_symbol(symbol, semaphore) for symbol in self.symbols),
            return_exceptions=True,
        )
        events = []
        for symbol, result in zip(self.symbols, results, strict=True):
            if isinstance(result, Exception):
                LOG.warning("nobitex_trade_fetch_failed symbol=%s error=%s", symbol, result)
            else:
                events.extend(result)
        if events:
            stored = await asyncio.to_thread(self.store.append_many, events, self.max_trade_age_ms)
            for event, result in zip(events, stored, strict=True):
                if event.exchange_ts_ms:
                    self.last_trade_ms[event.symbol] = max(
                        self.last_trade_ms.get(event.symbol, 0), event.exchange_ts_ms
                    )
                if result["accepted"]:
                    self.counters["trades"] += 1
                elif result["duplicate"]:
                    self.counters["duplicates"] += 1
                else:
                    self.counters["rejected"] += 1
            await self._update_trade_health({event.symbol for event in events})
        LOG.info("NOBITEX_MARGIN_TRADES fetched=%d counters=%s", len(events), self.counters)

    async def run_once(self):
        await self.refresh_metadata()
        await self.refresh_stats()
        await self.poll_orderbooks()
        await self.poll_trades()
        LOG.info(
            "NOBITEX_MARGIN_ONCE %s integrity=%s",
            json.dumps(self.counters, sort_keys=True),
            await asyncio.to_thread(self.store.integrity_check),
        )

    async def _loop(self, interval, callback):
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                await callback()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.exception("nobitex_margin_cycle_failed callback=%s", callback.__name__)
            delay = max(0.5, interval - (time.monotonic() - started))
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=delay)
            except TimeoutError:
                pass

    async def run(self):
        await self.refresh_metadata()
        await self.refresh_stats()
        await asyncio.gather(
            self._loop(self.orderbook_interval, self.poll_orderbooks),
            self._loop(self.trade_interval, self.poll_trades),
            self._loop(self.stats_interval, self.refresh_stats),
            self._loop(self.metadata_interval, self.refresh_metadata),
            self.run_trade_ws(),
        )


def main():
    parser = argparse.ArgumentParser(description="Read-only Nobitex Margin market data collector")
    parser.add_argument("--database", required=True)
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    parser.add_argument("--orderbook-interval", type=int, default=10)
    parser.add_argument("--trade-interval", type=int, default=60)
    parser.add_argument("--stats-interval", type=int, default=30)
    parser.add_argument("--metadata-interval", type=int, default=300)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    collector = NobitexMarginCollector(
        args.database,
        tuple(args.symbols.split(",")),
        args.orderbook_interval,
        args.trade_interval,
        args.stats_interval,
        args.metadata_interval,
    )

    async def serve():
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, collector.stop.set)
            except (NotImplementedError, RuntimeError):
                pass
        if args.once:
            await collector.run_once()
        else:
            await collector.run()

    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
