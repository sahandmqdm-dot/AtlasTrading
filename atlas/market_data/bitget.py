"""Read-only Bitget USDT perpetual market-data adapter.

This adapter intentionally exposes public market data only; it has no order API.
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from atlas.market_data.base import OHLCV, MarketDataProvider, ProviderCapabilities

_INTERVALS = {
    "1m": "1m", "3m": "3m", "5m": "5m", "15m": "15m",
    "30m": "30m", "1h": "1H", "2h": "2H", "4h": "4H",
    "6h": "6H", "12h": "12H", "1d": "1D", "1w": "1W",
}


class BitgetMarketDataError(RuntimeError):
    """Raised when Bitget public market data is unavailable or malformed."""


class BitgetMarketDataProvider(MarketDataProvider):
    name = "bitget"

    def __init__(self, timeout_seconds: float = 8.0,
                 base_url: str = "https://api.bitget.com") -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.timeout_seconds = timeout_seconds
        self.base_url = base_url.rstrip("/")

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            futures_ohlcv=True, funding_rate=True, open_interest=True, order_book=True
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
        except (HTTPError, URLError, TimeoutError, OSError,
                UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BitgetMarketDataError(f"Bitget request failed for {path}: {exc}") from exc
        if not isinstance(payload, dict) or payload.get("code") != "00000":
            code = payload.get("code", "invalid") if isinstance(payload, dict) else "invalid"
            message = payload.get("msg", "invalid response") if isinstance(payload, dict) else "invalid response"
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
        payload = self._get_json(
            "/api/v2/mix/market/contracts", {"productType": "USDT-FUTURES"}
        )
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise BitgetMarketDataError("Bitget contracts response is missing data")
        symbols = sorted({
            str(row.get("symbol", "")).upper()
            for row in rows
            if row.get("quoteCoin") == "USDT"
            and row.get("symbolType") == "perpetual"
            and row.get("symbolStatus") == "normal"
            # isRwa=YES identifies tokenized real-world assets such as equities
            # and commodities; Atlas v6 is crypto-futures-only.
            and row.get("isRwa") == "NO"
            and re.fullmatch(r"[A-Z0-9]{2,25}USDT", str(row.get("symbol", "")).upper())
        })
        if not symbols:
            raise BitgetMarketDataError("Bitget returned no active USDT perpetual contracts")
        return symbols

    def fetch_tickers(self) -> list[dict]:
        payload = self._get_json(
            "/api/v2/mix/market/tickers", {"productType": "USDT-FUTURES"}
        )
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
            "turnover_24h": float(self._positive(row["usdtVolume"], "24h USDT turnover")),
            "price_change_24h_pct": float(Decimal(str(row["change24h"])) * 100),
            "timestamp": datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC).isoformat(),
            "source": self.name,
        }

    def fetch_position_tiers(self, symbol: str) -> list[dict[str, float | int | str | bool]]:
        """Fetch public Bitget USDT-Futures position tiers for the requested contract.

        Bitget publishes tier bounds, maximum leverage and maintenance margin
        rate. Its public v2 response does not publish an MM deduction, so the
        normalized result explicitly marks that field as unavailable.
        """
        normalized = self._symbol(symbol)
        payload = self._get_json(
            "/api/v2/mix/market/query-position-lever",
            {"productType": "USDT-FUTURES", "symbol": normalized},
        )
        rows = payload.get("data")
        if not isinstance(rows, list) or not rows:
            raise BitgetMarketDataError("Bitget returned no USDT-Futures position tiers")
        parsed: list[dict[str, float | int | str | bool]] = []
        previous_end = Decimal("0")
        seen_levels: set[int] = set()
        try:
            for row in rows:
                if not isinstance(row, dict) or str(row.get("symbol", "")).upper() != normalized:
                    raise ValueError("position tier symbol mismatch or malformed row")
                level = int(row["level"])
                minimum = Decimal(str(row["startUnit"]))
                maximum = Decimal(str(row["endUnit"]))
                leverage = Decimal(str(row["leverage"]))
                mmr = Decimal(str(row["keepMarginRate"]))
                if level <= 0 or level in seen_levels:
                    raise ValueError("tier levels must be positive and unique")
                if (not all(x.is_finite() for x in (minimum, maximum, leverage, mmr))
                        or minimum < 0 or maximum <= minimum or minimum != previous_end
                        or leverage < 1 or leverage > 150
                        or not Decimal("0") < mmr < Decimal("1")):
                    raise ValueError("invalid or discontinuous Bitget tier bounds/rates")
                parsed.append({
                    "tier": level,
                    "min_notional": float(minimum),
                    "max_notional": float(maximum),
                    "maintenance_margin_rate": float(mmr),
                    "initial_margin_rate": None,
                    "max_leverage": float(leverage),
                    "maintenance_margin_deduction": 0.0,
                    "maintenance_margin_deduction_verified": False,
                    "symbol": normalized,
                    "source": "bitget_public_position_tier",
                })
                previous_end = maximum
                seen_levels.add(level)
        except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise BitgetMarketDataError(f"Invalid Bitget position tier data: {exc}") from exc
        return parsed

    def fetch_funding_rate_history(
        self, symbol: str, *, page_size: int = 100, page_no: int = 1
    ) -> list[dict[str, object]]:
        """Fetch realized USDT-perpetual funding settlements from Bitget.

        Bitget exposes at most the latest 90 days via this public endpoint.
        Pagination is page-number based; timestamps are settlement times.
        """
        normalized = self._symbol(symbol)
        if isinstance(page_size, bool) or not isinstance(page_size, int) or not 1 <= page_size <= 100:
            raise ValueError("page_size must be an integer from 1 to 100")
        if isinstance(page_no, bool) or not isinstance(page_no, int) or page_no < 1:
            raise ValueError("page_no must be a positive integer")
        payload = self._get_json(
            "/api/v2/mix/market/history-fund-rate",
            {"symbol": normalized, "productType": "USDT-FUTURES",
             "pageSize": str(page_size), "pageNo": str(page_no)},
        )
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise BitgetMarketDataError("Bitget funding history response is missing data")
        parsed = []
        seen = set()
        try:
            for row in rows:
                if not isinstance(row, dict) or row.get("symbol") != normalized:
                    raise ValueError("funding symbol mismatch or malformed row")
                timestamp_ms = int(row["fundingTime"])
                rate = Decimal(str(row["fundingRate"]))
                if timestamp_ms <= 0 or not rate.is_finite():
                    raise ValueError("invalid funding timestamp or rate")
                if timestamp_ms in seen:
                    raise ValueError("duplicate funding settlement timestamp")
                seen.add(timestamp_ms)
                parsed.append({
                    "symbol": normalized,
                    "timestamp": datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC),
                    "funding_rate": float(rate),
                    "source": self.name,
                })
        except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise BitgetMarketDataError(f"Invalid Bitget funding history: {exc}") from exc
        return sorted(parsed, key=lambda item: item["timestamp"])

    def fetch_ohlcv(self, symbol: str, timeframe: str, limit: int = 200, *, end_time_ms: int | None = None, historical: bool = False) -> list[OHLCV]:
        normalized = self._symbol(symbol)
        if timeframe not in _INTERVALS:
            raise ValueError(f"Unsupported timeframe: {timeframe}")
        max_limit = 200 if historical else 1000
        if not 1 <= limit <= max_limit:
            raise ValueError(f"limit must be between 1 and {max_limit}")
        params = {"productType": "USDT-FUTURES", "symbol": normalized,
                  "granularity": _INTERVALS[timeframe], "limit": str(limit)}
        if end_time_ms is not None:
            if isinstance(end_time_ms, bool) or not isinstance(end_time_ms, int) or end_time_ms <= 0:
                raise ValueError("end_time_ms must be a positive integer")
            params["endTime"] = str(end_time_ms)
        endpoint = "/api/v2/mix/market/history-candles" if historical else "/api/v2/mix/market/candles"
        payload = self._get_json(endpoint, params)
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
                parsed.append(OHLCV(
                    timestamp=datetime.fromtimestamp(ts / 1000, tz=UTC),
                    open=open_price, high=high, low=low, close=close,
                    volume=volume, symbol=normalized, timeframe=timeframe, source=self.name,
                ))
        except (ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise BitgetMarketDataError(f"Invalid Bitget candle data: {exc}") from exc
        return sorted(parsed, key=lambda candle: candle.timestamp)

    def fetch_order_book(self, symbol: str, limit: int = 50) -> dict:
        normalized = self._symbol(symbol)
        if not 1 <= limit <= 150:
            raise ValueError("order-book limit must be between 1 and 150")
        # Current public API v3 uses category + compact a/b arrays. The old
        # v2 mix endpoint is retained only for other legacy market methods.
        payload = self._get_json(
            "/api/v3/market/orderbook",
            {"category": "USDT-FUTURES", "symbol": normalized, "limit": str(limit)},
        )
        data = payload.get("data")
        if not isinstance(data, dict) or not data.get("b") or not data.get("a"):
            raise BitgetMarketDataError("Bitget order book is missing bid or ask levels")
        try:
            bids = [[self._positive(level[0], "bid price"), self._positive(level[1], "bid size")]
                    for level in data["b"]]
            asks = [[self._positive(level[0], "ask price"), self._positive(level[1], "ask size")]
                    for level in data["a"]]
            if any(bids[i][0] <= bids[i + 1][0] for i in range(len(bids) - 1)):
                raise ValueError("bids must be strictly descending")
            if any(asks[i][0] >= asks[i + 1][0] for i in range(len(asks) - 1)):
                raise ValueError("asks must be strictly ascending")
            if bids[0][0] >= asks[0][0]:
                raise ValueError("crossed or locked order book")
            timestamp_ms = int(data["ts"])
            if timestamp_ms <= 0:
                raise ValueError("invalid exchange timestamp")
        except (ValueError, TypeError, IndexError, KeyError, InvalidOperation) as exc:
            raise BitgetMarketDataError(f"Invalid Bitget order-book levels: {exc}") from exc
        return {"bids": bids, "asks": asks, "ts": str(timestamp_ms)}

    def fetch_order_book_snapshot(self, symbol: str, limit: int = 50) -> dict[str, object]:
        """Return a timestamped top-of-book spread snapshot; no local timestamp substitution."""
        normalized = self._symbol(symbol)
        data = self.fetch_order_book(normalized, limit=limit)
        try:
            timestamp_ms = int(data["ts"])
            bid = self._positive(data["bids"][0][0], "best bid")
            ask = self._positive(data["asks"][0][0], "best ask")
            bid_size = self._positive(data["bids"][0][1], "best bid size")
            ask_size = self._positive(data["asks"][0][1], "best ask size")
            if timestamp_ms <= 0 or bid >= ask:
                raise ValueError("invalid timestamp or crossed/locked top of book")
            mid = (bid + ask) / Decimal("2")
            spread_bps = (ask - bid) / mid * Decimal("10000")
            if not spread_bps.is_finite() or spread_bps <= 0:
                raise ValueError("invalid spread")
        except (KeyError, IndexError, TypeError, ValueError, InvalidOperation, OverflowError) as exc:
            raise BitgetMarketDataError(f"Invalid Bitget order-book snapshot: {exc}") from exc
        return {
            "symbol": normalized,
            "timestamp": datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC),
            "best_bid": float(bid), "best_ask": float(ask),
            "bid_size": float(bid_size), "ask_size": float(ask_size),
            "mid_price": float(mid), "spread_bps": float(spread_bps),
            "source": self.name,
        }
