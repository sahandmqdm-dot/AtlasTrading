"""Read-only Nobitex spot market-data provider.

This adapter exposes spot prices and candles only. It intentionally has no
account, authentication, futures, or order-placement functionality.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from atlas.market_data.base import OHLCV, MarketDataProvider, ProviderCapabilities
from atlas.market_data.trade_adapter_utils import build_trade_observation

_RESOLUTIONS = {
    "1m": "1",
    "5m": "5",
    "15m": "15",
    "30m": "30",
    "1h": "60",
    "3h": "180",
    "4h": "240",
    "6h": "360",
    "12h": "720",
    "1d": "D",
    "2d": "2D",
    "3d": "3D",
}


class NobitexMarketDataError(RuntimeError):
    """Raised for unavailable or malformed public Nobitex market data."""


class NobitexMarketDataProvider(MarketDataProvider):
    """Public read-only spot market data in native quote units (IRT or USDT)."""

    name = "nobitex"

    def __init__(
        self, timeout_seconds: float = 8.0, base_url: str = "https://apiv2.nobitex.ir"
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.timeout_seconds = timeout_seconds
        self.base_url = base_url.rstrip("/")

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(spot_ohlcv=True, spot_ticker=True, order_book=True, public_trades=True)

    @staticmethod
    def _unit_metadata(symbol: str) -> tuple[str, str, str, Decimal, str]:
        """Return canonical unit, API quote code, raw OHLC unit, multiplier and normalization.

        Nobitex RLS order-book/stats prices are rial, but UDF OHLC prices for IRT
        markets are toman. USDT markets are already denominated consistently.
        """
        normalized = NobitexMarketDataProvider._symbol(symbol)
        match = re.fullmatch(r"([A-Z0-9]+)(IRT|RLS|USDT)", normalized)
        if not match:
            raise ValueError("unsupported Nobitex quote unit; expected IRT/RLS/USDT")
        _, quote = match.groups()
        if quote in {"IRT", "RLS"}:
            return "IRR", "rls", "TOMAN", Decimal(10), "TOMAN_TO_IRR_X10"
        return "USDT", "usdt", "USDT", Decimal(1), "IDENTITY"

    @staticmethod
    def _symbol(symbol: str) -> str:
        if not isinstance(symbol, str):
            raise ValueError("symbol must be a string")
        normalized = symbol.strip().upper().replace("/", "").replace("-", "")
        if not re.fullmatch(r"[A-Z0-9]{5,24}", normalized):
            raise ValueError("invalid Nobitex market symbol, e.g. BTCIRT or BTCUSDT")
        return normalized

    def _get_json(self, path: str, params: dict[str, str] | None = None) -> dict:
        query = f"?{urlencode(params)}" if params else ""
        request = Request(
            f"{self.base_url}{path}{query}",
            headers={"User-Agent": "AtlasTrading/0.3", "Accept": "application/json"},
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (
            HTTPError,
            URLError,
            TimeoutError,
            OSError,
            UnicodeDecodeError,
            json.JSONDecodeError,
        ) as exc:
            raise NobitexMarketDataError(f"Nobitex public API request failed: {exc}") from exc
        if not isinstance(payload, dict):
            raise NobitexMarketDataError("Nobitex returned a non-object response")
        if payload.get("status") != "ok" and payload.get("s") not in {"ok", "no_data"}:
            raise NobitexMarketDataError(
                str(payload.get("message") or payload.get("errmsg") or "Nobitex API error")
            )
        return payload

    @staticmethod
    def _decimal(value: object, field: str, *, allow_zero: bool = False) -> Decimal:
        try:
            result = Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise NobitexMarketDataError(f"Invalid Nobitex {field}") from exc
        if not result.is_finite() or (result < 0 if allow_zero else result <= 0):
            raise NobitexMarketDataError(f"Invalid Nobitex {field}")
        return result

    def health(self) -> dict[str, str]:
        try:
            payload = self._get_json("/market/stats")
            markets = payload.get("stats")
            if not isinstance(markets, dict) or not markets:
                raise NobitexMarketDataError("Nobitex market stats are empty")
            return {"provider": self.name, "status": "online", "market_type": "spot"}
        except NobitexMarketDataError as exc:
            return {
                "provider": self.name,
                "status": "unavailable",
                "market_type": "spot",
                "detail": str(exc),
            }

    def fetch_market_stats(self) -> list[dict[str, object]]:
        """Fetch all public spot market stats in one API request."""
        payload = self._get_json("/market/stats")
        markets = payload.get("stats")
        if not isinstance(markets, dict):
            raise NobitexMarketDataError("Nobitex market stats are missing")
        rows: list[dict[str, object]] = []
        for key, raw in markets.items():
            if key == "global" or not isinstance(key, str) or not isinstance(raw, dict):
                continue
            parts = key.split("-")
            if len(parts) != 2:
                continue
            base, quote_code = parts[0].upper(), parts[1].upper()
            quote = "IRR" if quote_code == "RLS" else quote_code
            if quote not in {"IRR", "USDT"}:
                continue
            symbol = f"{base}{'IRT' if quote == 'IRR' else quote}"
            if not re.fullmatch(r"[A-Z0-9]{5,24}", symbol):
                continue
            try:
                last = self._decimal(raw.get("latest"), "latest price")
                bid = self._decimal(raw.get("bestBuy"), "best bid")
                ask = self._decimal(raw.get("bestSell"), "best ask")
                change = Decimal(str(raw.get("dayChange")))
                volume_base = self._decimal(raw.get("volumeSrc"), "base volume", allow_zero=True)
                volume_quote = self._decimal(raw.get("volumeDst"), "quote volume", allow_zero=True)
                if (
                    not change.is_finite()
                    or bid > ask
                    or self._decimal(raw.get("dayLow"), "day low") <= 0
                ):
                    continue
            except (NobitexMarketDataError, InvalidOperation, ValueError):
                continue
            rows.append(
                {
                    "symbol": symbol,
                    "base_currency": base,
                    "quote_currency": quote_code,
                    "source_quote_currency": quote_code,
                    "price_unit": quote,
                    "last_price": float(last),
                    "best_bid": float(bid),
                    "best_ask": float(ask),
                    "day_change_pct": float(change),
                    "volume_base": float(volume_base),
                    "volume_quote": float(volume_quote),
                    "is_closed": bool(raw.get("isClosed", False)),
                    "source": self.name,
                }
            )
        return rows

    def fetch_available_symbols(self) -> list[str]:
        payload = self._get_json("/market/stats")
        markets = payload.get("stats")
        if not isinstance(markets, dict):
            raise NobitexMarketDataError("Nobitex market list is missing")
        symbols = set()
        for key, row in markets.items():
            if key == "global" or not isinstance(key, str) or not isinstance(row, dict):
                continue
            parts = key.split("-")
            if len(parts) != 2:
                continue
            src, dst = parts[0].upper(), parts[1].upper()
            quote = "IRT" if dst == "RLS" else dst
            normalized = f"{src}{quote}"
            if re.fullmatch(r"[A-Z0-9]{5,24}", normalized):
                symbols.add(normalized)
        if not symbols:
            raise NobitexMarketDataError("No Nobitex spot symbols found")
        return sorted(symbols)

    def fetch_ticker(self, symbol: str) -> dict[str, object]:
        normalized = self._symbol(symbol)
        match = re.fullmatch(r"([A-Z0-9]+)(IRT|RLS|USDT)", normalized)
        if not match:
            raise ValueError("supported quote currencies are IRT, RLS and USDT")
        src, requested_quote = match.groups()
        (canonical_unit, source_quote, source_price_unit, _, normalization) = (
            self._unit_metadata(normalized)
        )
        dst = source_quote
        payload = self._get_json("/market/stats", {"srcCurrency": src.lower(), "dstCurrency": dst})
        stats = payload.get("stats")
        row = stats.get(f"{src.lower()}-{dst}") if isinstance(stats, dict) else None
        if not isinstance(row, dict):
            raise NobitexMarketDataError(f"Nobitex has no stats for {normalized}")
        latest = self._decimal(row.get("latest"), "latest price")
        bid = self._decimal(row.get("bestBuy"), "best bid")
        ask = self._decimal(row.get("bestSell"), "best ask")
        if bid > ask:
            raise NobitexMarketDataError("Nobitex bid exceeds ask")
        result: dict[str, object] = {
            "symbol": normalized,
            "last_price": float(latest),
            "best_bid": float(bid),
            "best_ask": float(ask),
            "day_low": float(self._decimal(row.get("dayLow"), "day low")),
            "day_high": float(self._decimal(row.get("dayHigh"), "day high")),
            "day_open": float(self._decimal(row.get("dayOpen"), "day open")),
            "day_change_pct": float(Decimal(str(row.get("dayChange")))),
            "volume_base": float(
                self._decimal(row.get("volumeSrc"), "base volume", allow_zero=True)
            ),
            "volume_quote": float(
                self._decimal(row.get("volumeDst"), "quote volume", allow_zero=True)
            ),
            "is_closed": bool(row.get("isClosed", False)),
            "source": self.name,
            "quote_currency": source_quote.upper(),
            "source_quote_currency": source_quote.upper(),
            "price_unit": canonical_unit,
            "source_price_unit": source_price_unit,
            "normalization": normalization,
        }
        # The API's 'mark' is retained as a distinct spot reference field;
        # it is NOT a derivatives mark price and must never feed futures liquidation logic.
        if row.get("mark") is not None:
            result["spot_reference_price"] = float(
                self._decimal(row["mark"], "spot reference price")
            )
        return result

    def fetch_order_book(self, symbol: str) -> dict[str, object]:
        normalized = self._symbol(symbol)
        received_at = datetime.now(UTC)
        payload = self._get_json(f"/v3/orderbook/{normalized}")
        bids, asks = payload.get("bids"), payload.get("asks")
        if not isinstance(bids, list) or not isinstance(asks, list) or not bids or not asks:
            raise NobitexMarketDataError("Nobitex order book is missing bid or ask levels")

        def parse_levels(levels: list) -> list[tuple[Decimal, Decimal]]:
            parsed = []
            for level in levels:
                if not isinstance(level, list) or len(level) != 2:
                    raise NobitexMarketDataError("Malformed Nobitex order-book level")
                price = self._decimal(level[0], "order-book price")
                amount = self._decimal(level[1], "order-book amount")
                # Preserve Decimal precision for downstream spread/depth analysis.
                parsed.append((price, amount))
            return parsed

        parsed_bids, parsed_asks = parse_levels(bids), parse_levels(asks)
        if max(price for price, _ in parsed_bids) > min(price for price, _ in parsed_asks):
            raise NobitexMarketDataError("Nobitex order book is crossed")
        (canonical_unit, source_quote, source_price_unit, _, normalization) = (
            self._unit_metadata(normalized)
        )
        try:
            timestamp_ms = int(payload["lastUpdate"])
            if timestamp_ms <= 0:
                raise ValueError("lastUpdate must be positive Unix milliseconds")
            observed_at = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC)
        except (KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
            raise NobitexMarketDataError("Nobitex order book has no valid exchange update time") from exc
        raw_payload_hash = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        processed_at = datetime.now(UTC)
        return {
            "symbol": normalized,
            "price_unit": canonical_unit,
            "source_quote_currency": source_quote.upper(),
            "source_price_unit": source_price_unit,
            "normalization": normalization,
            "bids": parsed_bids,
            "asks": parsed_asks,
            "last_price": float(self._decimal(payload.get("lastTradePrice"), "last trade price")),
            "timestamp_ms": timestamp_ms,
            "observed_at": observed_at.isoformat(),
            "received_at": received_at.isoformat(),
            "processed_at": processed_at.isoformat(),
            "timestamp_precision": "ms",
            "timestamp_semantics": "ORDER_BOOK_SNAPSHOT_TIME",
            "source_clock": "NOBITEX_ORDERBOOK_LAST_UPDATE",
            "source_timezone": "UTC",
            "snapshot_kind": "REST_SNAPSHOT",
            "raw_payload_hash": raw_payload_hash,
            "source": self.name,
        }

    def fetch_public_trades(self, symbol: str):
        """Fetch public Nobitex spot trades; missing exchange trade IDs stay missing.

        The documented REST payload has no stable trade identifier. Observations
        are retained with raw row hashes but the PIT audit will reject them until
        the producer supplies a verifiable trade ID.
        """
        normalized = self._symbol(symbol)
        received_at = datetime.now(UTC)
        payload = self._get_json(f"/v2/trades/{normalized}")
        rows = payload.get("trades")
        if not isinstance(rows, list) or not rows:
            raise NobitexMarketDataError("Nobitex public trades response is empty or malformed")
        processed_at = datetime.now(UTC)
        observations = []
        try:
            for row in reversed(rows):
                if not isinstance(row, dict):
                    raise ValueError("Nobitex trade row must be an object")
                observations.append(build_trade_observation(
                    source=self.name, instrument=normalized, channel="rest_recent_trades",
                    row=row, trade_id=None, event_time_ms=row.get("time"),
                    price=row.get("price"), quantity=row.get("volume"), side=row.get("type"),
                    received_at=received_at, processed_at=processed_at,
                    source_clock="NOBITEX_PUBLIC_TRADE_TIME",
                ))
        except (ValueError, TypeError) as exc:
            raise NobitexMarketDataError(f"Invalid Nobitex public trade data: {exc}") from exc
        return tuple(observations)

    def fetch_ohlcv(self, symbol: str, timeframe: str, limit: int = 200) -> list[OHLCV]:
        normalized = self._symbol(symbol)
        if timeframe not in _RESOLUTIONS:
            raise ValueError(f"Unsupported Nobitex timeframe: {timeframe}")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        canonical_unit, _, source_price_unit, multiplier, normalization = (
            self._unit_metadata(normalized)
        )
        now = int(datetime.now(UTC).timestamp())
        payload = self._get_json(
            "/market/udf/history",
            {
                "symbol": normalized,
                "resolution": _RESOLUTIONS[timeframe],
                "to": str(now),
                "countback": str(limit),
            },
        )
        if payload.get("s") == "no_data":
            return []
        if payload.get("s") != "ok":
            raise NobitexMarketDataError(str(payload.get("errmsg", "Invalid OHLC response")))
        columns = [payload.get(key) for key in ("t", "o", "h", "l", "c", "v")]
        if any(not isinstance(col, list) for col in columns):
            raise NobitexMarketDataError("Nobitex OHLC response has missing columns")
        if len({len(col) for col in columns}) != 1:
            raise NobitexMarketDataError("Nobitex OHLC columns have inconsistent lengths")
        candles = []
        try:
            for ts, op, hi, lo, close, volume in zip(*columns, strict=True):
                timestamp = int(ts)
                prices = [self._decimal(x, "OHLC price") * multiplier for x in (op, hi, lo, close)]
                vol = self._decimal(volume, "OHLC volume", allow_zero=True)
                open_price, high_price, low_price, close_price = prices
                if high_price < max(open_price, close_price, low_price) or low_price > min(
                    open_price, close_price, high_price
                ):
                    raise NobitexMarketDataError("Nobitex returned inconsistent OHLC values")
                candles.append(
                    OHLCV(
                        timestamp=datetime.fromtimestamp(timestamp, tz=UTC),
                        open=open_price,
                        high=high_price,
                        low=low_price,
                        close=close_price,
                        volume=vol,
                        symbol=normalized,
                        timeframe=timeframe,
                        source=self.name,
                        quote_unit=canonical_unit,
                        source_price_unit=source_price_unit,
                        normalization=normalization,
                    )
                )
        except (ValueError, TypeError, OverflowError) as exc:
            if isinstance(exc, NobitexMarketDataError):
                raise
            raise NobitexMarketDataError(f"Invalid Nobitex OHLC data: {exc}") from exc
        return sorted(candles, key=lambda candle: candle.timestamp)
