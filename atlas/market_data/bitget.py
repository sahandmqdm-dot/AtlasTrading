"""Read-only Bitget USDT perpetual market-data adapter.

This adapter intentionally exposes public market data only; it has no order API.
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

_INTERVALS = {
    "1m": "1m",
    "3m": "3m",
    "5m": "5m",
    "15m": "15m",
    "30m": "30m",
    "1h": "1H",
    "2h": "2H",
    "4h": "4H",
    "6h": "6H",
    "12h": "12H",
    "1d": "1D",
    "1w": "1W",
}


class BitgetMarketDataError(RuntimeError):
    """Raised when Bitget public market data is unavailable or malformed."""


class BitgetMarketDataProvider(MarketDataProvider):
    name = "bitget"

    def __init__(
        self, timeout_seconds: float = 8.0, base_url: str = "https://api.bitget.com"
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.timeout_seconds = timeout_seconds
        self.base_url = base_url.rstrip("/")

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            futures_ohlcv=True,
            funding_rate=True,
            open_interest=True,
            order_book=True,
            public_trades=True,
        )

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
            raise BitgetMarketDataError(f"Bitget request failed for {path}: {exc}") from exc
        if not isinstance(payload, dict) or payload.get("code") != "00000":
            code = payload.get("code", "invalid") if isinstance(payload, dict) else "invalid"
            message = (
                payload.get("msg", "invalid response")
                if isinstance(payload, dict)
                else "invalid response"
            )
            raise BitgetMarketDataError(f"Bitget API error {code}: {message}")
        return payload

    @staticmethod
    def _symbol(symbol: str) -> str:
        normalized = symbol.strip().upper().replace("/", "").replace("-", "")
        if not re.fullmatch(r"[A-Z0-9]{2,25}USDT", normalized):
            raise ValueError("Only USDT-margined perpetual symbols are supported")
        return normalized

    @staticmethod
    def _positive(value, field: str) -> Decimal:
        try:
            number = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise BitgetMarketDataError(f"Invalid {field}") from exc
        if not number.is_finite() or number <= 0:
            raise BitgetMarketDataError(f"Invalid {field}")
        return number

    def fetch_available_symbols(self) -> list[str]:
        payload = self._get_json("/api/v2/mix/market/contracts", {"productType": "USDT-FUTURES"})
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise BitgetMarketDataError("Bitget contracts response is missing data")
        symbols = sorted(
            {
                str(row.get("symbol", "")).upper()
                for row in rows
                if row.get("quoteCoin") == "USDT"
                and row.get("symbolType") == "perpetual"
                and row.get("symbolStatus") == "normal"
                # isRwa=YES identifies tokenized real-world assets such as equities
                # and commodities; Atlas v6 is crypto-futures-only.
                and row.get("isRwa") == "NO"
                and re.fullmatch(r"[A-Z0-9]{2,25}USDT", str(row.get("symbol", "")).upper())
            }
        )
        if not symbols:
            raise BitgetMarketDataError("Bitget returned no active USDT perpetual contracts")
        return symbols

    def fetch_tickers(self) -> list[dict]:
        payload = self._get_json("/api/v2/mix/market/tickers", {"productType": "USDT-FUTURES"})
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise BitgetMarketDataError("Bitget tickers response is missing data")
        return rows

    def fetch_ticker(self, symbol: str) -> dict:
        normalized = self._symbol(symbol)
        payload = self._get_json(
            "/api/v2/mix/market/ticker",
            {"productType": "USDT-FUTURES", "symbol": normalized},
        )
        rows = payload.get("data")
        if not isinstance(rows, list) or len(rows) != 1 or rows[0].get("symbol") != normalized:
            raise BitgetMarketDataError("Bitget ticker did not return the requested symbol")
        return rows[0]

    def fetch_mark_price(self, symbol: str) -> dict:
        normalized = self._symbol(symbol)
        payload = self._get_json(
            "/api/v2/mix/market/symbol-price",
            {"productType": "USDT-FUTURES", "symbol": normalized},
        )
        rows = payload.get("data")
        if not isinstance(rows, list) or len(rows) != 1:
            raise BitgetMarketDataError("Bitget mark-price response is malformed")
        row = rows[0]
        if row.get("symbol") != normalized:
            raise BitgetMarketDataError("Bitget mark-price symbol mismatch")
        timestamp_ms = int(row["ts"])
        if timestamp_ms <= 0:
            raise BitgetMarketDataError("Invalid Bitget mark-price timestamp")
        return {
            "symbol": normalized,
            "mark_price": float(self._positive(row["markPrice"], "mark price")),
            "last_price": float(self._positive(row["price"], "last price")),
            "index_price": float(self._positive(row["indexPrice"], "index price")),
            "timestamp": datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC).isoformat(),
            "source": self.name,
        }

    def fetch_current_derivatives_metrics(self, symbol: str) -> dict:
        normalized = self._symbol(symbol)
        row = self.fetch_ticker(normalized)
        try:
            funding = Decimal(str(row["fundingRate"]))
            oi = Decimal(str(row["holdingAmount"]))
            timestamp_ms = int(row["ts"])
            if not funding.is_finite() or not oi.is_finite() or oi < 0 or timestamp_ms <= 0:
                raise ValueError("invalid derivatives metric")
        except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
            raise BitgetMarketDataError(f"Invalid Bitget derivatives metrics: {exc}") from exc
        return {
            "symbol": normalized,
            "funding_rate": float(funding),
            "open_interest": float(oi),
            "open_interest_unit": "BASE_ASSET",
            "turnover_24h": float(self._positive(row["usdtVolume"], "24h USDT turnover")),
            "price_change_24h_pct": float(Decimal(str(row["change24h"])) * 100),
            "timestamp": datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC).isoformat(),
            "source": self.name,
        }

    def fetch_public_trades(self, symbol: str, *, limit: int = 100):
        """Fetch recent USDT-futures public fills (maximum 100)."""
        normalized = self._symbol(symbol)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        received_at = datetime.now(UTC)
        payload = self._get_json(
            "/api/v3/market/fills",
            {"category": "USDT-FUTURES", "symbol": normalized, "limit": str(limit)},
        )
        rows = payload.get("data")
        if not isinstance(rows, list) or not rows:
            raise BitgetMarketDataError("Bitget recent public fills response is empty or malformed")
        processed_at = datetime.now(UTC)
        observations = []
        try:
            for row in reversed(rows):
                if not isinstance(row, dict):
                    raise ValueError("Bitget trade row must be an object")
                observations.append(
                    build_trade_observation(
                        source=self.name,
                        instrument=normalized,
                        channel="rest_recent_trades",
                        row=row,
                        trade_id=row.get("execId"),
                        event_time_ms=row.get("ts"),
                        price=row.get("price"),
                        quantity=row.get("size"),
                        side=row.get("side"),
                        received_at=received_at,
                        processed_at=processed_at,
                        source_clock="BITGET_PUBLIC_FILL_TS",
                    )
                )
        except (ValueError, TypeError) as exc:
            raise BitgetMarketDataError(f"Invalid Bitget public trade data: {exc}") from exc
        return tuple(observations)

    def fetch_ohlcv(self, symbol: str, timeframe: str, limit: int = 200) -> list[OHLCV]:
        normalized = self._symbol(symbol)
        if timeframe not in _INTERVALS:
            raise ValueError(f"Unsupported timeframe: {timeframe}")
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        payload = self._get_json(
            "/api/v2/mix/market/candles",
            {
                "productType": "USDT-FUTURES",
                "symbol": normalized,
                "granularity": _INTERVALS[timeframe],
                "limit": str(limit),
            },
        )
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise BitgetMarketDataError("Bitget candle response is missing data")
        parsed = []
        seen = set()
        try:
            for row in rows:
                if not isinstance(row, list) or len(row) < 6:
                    raise ValueError("malformed candle row")
                ts = int(row[0])
                values = [self._positive(v, "OHLC price") for v in row[1:5]]
                open_price, high, low, close = values
                volume = Decimal(str(row[5]))
                if ts <= 0 or not volume.is_finite() or volume < 0:
                    raise ValueError("invalid candle timestamp or volume")
                if high < max(open_price, low, close) or low > min(open_price, high, close):
                    raise ValueError("inconsistent candle OHLC range")
                if ts in seen:
                    raise ValueError("duplicate candle timestamp")
                seen.add(ts)
                parsed.append(
                    OHLCV(
                        timestamp=datetime.fromtimestamp(ts / 1000, tz=UTC),
                        open=open_price,
                        high=high,
                        low=low,
                        close=close,
                        volume=volume,
                        symbol=normalized,
                        timeframe=timeframe,
                        source=self.name,
                    )
                )
        except (ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise BitgetMarketDataError(f"Invalid Bitget candle data: {exc}") from exc
        return sorted(parsed, key=lambda candle: candle.timestamp)

    def fetch_order_book(self, symbol: str, limit: int = 50) -> dict:
        normalized = self._symbol(symbol)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 150:
            raise ValueError("order-book limit must be between 1 and 150")
        received_at = datetime.now(UTC)
        payload = self._get_json(
            "/api/v2/mix/market/orderbook",
            {"productType": "USDT-FUTURES", "symbol": normalized, "limit": str(limit)},
        )
        data = payload.get("data")
        if not isinstance(data, dict) or not data.get("bids") or not data.get("asks"):
            raise BitgetMarketDataError("Bitget order book is missing bid or ask levels")
        observed_at = None
        timestamp_precision = None
        source_clock = "BITGET_ORDERBOOK_TIME_UNAVAILABLE"
        if data.get("ts") is not None:
            try:
                timestamp_ms = int(data["ts"])
                if timestamp_ms <= 0:
                    raise ValueError("timestamp must be positive")
                observed_at = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC)
                timestamp_precision = "ms"
                source_clock = "BITGET_ORDERBOOK_TS"
            except (TypeError, ValueError, OverflowError, OSError) as exc:
                raise BitgetMarketDataError("Bitget order book has invalid ts") from exc
        processed_at = datetime.now(UTC)
        raw_payload_hash = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
                "utf-8"
            )
        ).hexdigest()
        return {
            **data,
            "symbol": normalized,
            "source": self.name,
            "observed_at": observed_at.isoformat() if observed_at else None,
            "received_at": received_at.isoformat(),
            "processed_at": processed_at.isoformat(),
            "timestamp_precision": timestamp_precision,
            "timestamp_semantics": "ORDER_BOOK_SNAPSHOT_TIME" if observed_at else "UNKNOWN",
            "source_clock": source_clock,
            "source_timezone": "UTC",
            "snapshot_kind": "REST_SNAPSHOT",
            "raw_payload_hash": raw_payload_hash,
            "source_timestamp_available": observed_at is not None,
        }
