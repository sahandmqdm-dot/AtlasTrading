"""Read-only Bybit V5 public market-data adapter."""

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
    "1m": "1",
    "3m": "3",
    "5m": "5",
    "15m": "15",
    "30m": "30",
    "1h": "60",
    "2h": "120",
    "4h": "240",
    "6h": "360",
    "12h": "720",
    "1d": "D",
    "1w": "W",
    "1M": "M",
}


class BybitMarketDataError(RuntimeError):
    """Raised when Bybit returns invalid or unavailable public market data."""


class BybitMarketDataProvider(MarketDataProvider):
    """Bybit V5 public kline adapter for spot or linear perpetual markets.

    No API key is accepted or required. This adapter exposes no trading methods.
    """

    name = "bybit"

    def __init__(
        self,
        market_type: str = "spot",
        timeout_seconds: float = 5.0,
        base_url: str = "https://api.bybit.com",
    ) -> None:
        normalized = market_type.strip().lower()
        if normalized not in {"spot", "linear"}:
            raise ValueError("market_type must be 'spot' or 'linear'")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.market_type = normalized
        self.timeout_seconds = timeout_seconds
        self.base_url = base_url.rstrip("/")

    def capabilities(self) -> ProviderCapabilities:
        if self.market_type == "spot":
            return ProviderCapabilities(spot_ohlcv=True, spot_ticker=True)
        return ProviderCapabilities(futures_ohlcv=True)

    def _get_json(self, path: str, params: dict[str, str]) -> dict:
        url = f"{self.base_url}{path}?{urlencode(params)}"
        request = Request(
            url,
            headers={"User-Agent": "AtlasTrading/0.1", "Accept": "application/json"},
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
            raise BybitMarketDataError(f"Bybit public API request failed: {exc}") from exc
        if not isinstance(payload, dict) or payload.get("retCode") != 0:
            code = payload.get("retCode") if isinstance(payload, dict) else "invalid"
            message = (
                payload.get("retMsg", "invalid response")
                if isinstance(payload, dict)
                else "invalid response"
            )
            raise BybitMarketDataError(f"Bybit API error {code}: {message}")
        return payload

    def health(self) -> dict[str, str]:
        try:
            payload = self._get_json("/v5/market/time", {})
            result = payload.get("result", {})
            if not result:
                raise BybitMarketDataError("Bybit time response is missing result")
            return {
                "provider": self.name,
                "status": "online",
                "market_type": self.market_type,
            }
        except BybitMarketDataError as exc:
            return {
                "provider": self.name,
                "status": "unavailable",
                "market_type": self.market_type,
                "detail": str(exc),
            }

    def fetch_ohlcv(self, symbol: str, timeframe: str, limit: int = 200) -> list[OHLCV]:
        normalized_symbol = symbol.strip().upper().replace("/", "")
        if not re.fullmatch(r"[A-Z0-9]{5,30}", normalized_symbol):
            raise ValueError("symbol must contain 5-30 alphanumeric characters")
        if timeframe not in _INTERVALS:
            raise ValueError(f"Unsupported timeframe: {timeframe}")
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")

        payload = self._get_json(
            "/v5/market/kline",
            {
                "category": self.market_type,
                "symbol": normalized_symbol,
                "interval": _INTERVALS[timeframe],
                "limit": str(limit),
            },
        )
        rows = payload.get("result", {}).get("list")
        if not isinstance(rows, list):
            raise BybitMarketDataError("Bybit kline response is missing result.list")

        candles: list[OHLCV] = []
        try:
            for row in rows:
                if not isinstance(row, list) or len(row) < 6:
                    raise BybitMarketDataError("Malformed Bybit kline row")
                timestamp = datetime.fromtimestamp(int(row[0]) / 1000, tz=UTC)
                values = [Decimal(str(value)) for value in row[1:6]]
                if any(not value.is_finite() or value < 0 for value in values):
                    raise BybitMarketDataError("Bybit returned invalid OHLCV values")
                open_price, high, low, close, volume = values
                if min(open_price, high, low, close) <= 0:
                    raise BybitMarketDataError("Bybit returned non-positive price")
                if high < max(open_price, close, low) or low > min(open_price, close, high):
                    raise BybitMarketDataError("Bybit returned inconsistent OHLC values")
                candles.append(
                    OHLCV(
                        timestamp=timestamp,
                        open=open_price,
                        high=high,
                        low=low,
                        close=close,
                        volume=volume,
                        symbol=normalized_symbol,
                        timeframe=timeframe,
                        source="bybit",
                    )
                )
        except (ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise BybitMarketDataError(f"Invalid Bybit kline data: {exc}") from exc

        return sorted(candles, key=lambda candle: candle.timestamp)


    def fetch_ohlcv_range(
        self, symbol: str, timeframe: str, start: datetime, end: datetime, *, max_pages: int = 100
    ) -> list[OHLCV]:
        """Fetch an exact inclusive range using Bybit V5 backward pagination."""
        from datetime import timedelta
        normalized_symbol = symbol.strip().upper().replace("/", "")
        if not re.fullmatch(r"[A-Z0-9]{5,30}", normalized_symbol):
            raise ValueError("symbol must contain 5-30 alphanumeric characters")
        if timeframe not in _INTERVALS or timeframe in {"1M", "1w"}:
            raise ValueError("range pagination supports fixed intraday and daily timeframes only")
        if start.tzinfo is None or start.utcoffset() is None or end.tzinfo is None or end.utcoffset() is None:
            raise ValueError("start and end must be timezone-aware")
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
            raise ValueError("max_pages must be a positive integer")
        start_utc, end_utc = start.astimezone(UTC), end.astimezone(UTC)
        if end_utc < start_utc:
            raise ValueError("end must not precede start")
        amount = int(timeframe[:-1])
        seconds = {"m": 60, "h": 3600, "d": 86400, "w": 604800}[timeframe[-1]]
        interval_ms = amount * seconds * 1000
        start_ms = int(start_utc.timestamp() * 1000)
        end_ms = int(end_utc.timestamp() * 1000)
        if start_ms % interval_ms or end_ms % interval_ms:
            raise ValueError("start and end must align to candle-open boundaries")
        expected = list(range(start_ms, end_ms + 1, interval_ms))
        if len(expected) > max_pages * 1000:
            raise ValueError("requested range exceeds max_pages * 1000 candles")
        collected: dict[int, OHLCV] = {}
        cursor_end = end_ms
        for _ in range(max_pages):
            payload = self._get_json("/v5/market/kline", {
                "category": self.market_type, "symbol": normalized_symbol,
                "interval": _INTERVALS[timeframe], "start": str(start_ms),
                "end": str(cursor_end), "limit": "1000",
            })
            rows = payload.get("result", {}).get("list")
            if not isinstance(rows, list):
                raise BybitMarketDataError("Bybit kline response is missing result.list")
            if not rows:
                break
            page_stamps = []
            for row in rows:
                if not isinstance(row, list) or len(row) < 6:
                    raise BybitMarketDataError("Malformed Bybit kline row")
                try:
                    stamp = int(row[0])
                    values = [Decimal(str(value)) for value in row[1:6]]
                    if any(not value.is_finite() or value < 0 for value in values):
                        raise ValueError("invalid OHLCV number")
                    op, high, low, close, volume = values
                    if min(op, high, low, close) <= 0 or high < max(op, close, low) or low > min(op, close, high):
                        raise ValueError("inconsistent OHLC values")
                except (ValueError, TypeError, InvalidOperation, OverflowError) as exc:
                    raise BybitMarketDataError(f"Invalid Bybit kline data: {exc}") from exc
                page_stamps.append(stamp)
                if start_ms <= stamp <= end_ms:
                    candle = OHLCV(datetime.fromtimestamp(stamp / 1000, tz=UTC), op, high, low, close, volume, normalized_symbol, timeframe, self.name)
                    if stamp in collected and collected[stamp] != candle:
                        raise BybitMarketDataError("conflicting duplicate candle across pages")
                    collected[stamp] = candle
            oldest = min(page_stamps)
            if oldest <= start_ms:
                break
            next_end = oldest - 1
            if next_end >= cursor_end:
                raise BybitMarketDataError("pagination cursor did not move backwards")
            cursor_end = next_end
        else:
            raise BybitMarketDataError("historical pagination exceeded max_pages")
        if sorted(collected) != expected:
            raise BybitMarketDataError(f"historical range incomplete: expected {len(expected)} candles, received {len(collected)}")
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        if any(stamp + interval_ms > now_ms for stamp in expected):
            raise BybitMarketDataError("requested range contains an unclosed candle")
        return [collected[stamp] for stamp in expected]
