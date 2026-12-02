"""Read-only OKX V5 linear perpetual market-data adapter."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from atlas.market_data.base import (
    FundingRateRecord,
    OHLCV,
    MarketDataProvider,
    ProviderCapabilities,
)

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


class OKXMarketDataError(RuntimeError):
    """Raised when OKX returns invalid or unavailable public market data."""


class OKXMarketDataProvider(MarketDataProvider):
    """Public, read-only USDT linear-swap candles. No credentials or order methods."""

    name = "okx"

    def __init__(self, timeout_seconds: float = 8.0, base_url: str = "https://www.okx.com") -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.timeout_seconds = timeout_seconds
        self.base_url = base_url.rstrip("/")

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            futures_ohlcv=True,
            funding_rate=True,
            open_interest=True,
            liquidations=True,
            order_book=True,
        )

    def _get_json(self, path: str, params: dict[str, str] | None = None) -> dict:
        query = f"?{urlencode(params)}" if params else ""
        request = Request(
            f"{self.base_url}{path}{query}",
            headers={"User-Agent": "AtlasTrading/0.2", "Accept": "application/json"},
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
            raise OKXMarketDataError(f"OKX public API request failed: {exc}") from exc
        if not isinstance(payload, dict) or payload.get("code") != "0":
            code = payload.get("code", "invalid") if isinstance(payload, dict) else "invalid"
            message = (
                payload.get("msg", "invalid response")
                if isinstance(payload, dict)
                else "invalid response"
            )
            raise OKXMarketDataError(f"OKX API error {code}: {message}")
        return payload

    def health(self) -> dict[str, str]:
        try:
            payload = self._get_json("/api/v5/public/time")
            if not payload.get("data"):
                raise OKXMarketDataError("OKX time response is missing data")
            return {"provider": self.name, "status": "online", "market_type": "linear"}
        except OKXMarketDataError as exc:
            return {
                "provider": self.name,
                "status": "unavailable",
                "market_type": "linear",
                "detail": str(exc),
            }

    @staticmethod
    def _instrument_id(symbol: str) -> str:
        normalized = symbol.strip().upper().replace("/", "").replace("-", "")
        if normalized.endswith("USDT"):
            base = normalized[:-4]
            if re.fullmatch(r"[A-Z0-9]{2,15}", base):
                return f"{base}-USDT-SWAP"
        if re.fullmatch(r"[A-Z0-9]{2,15}-USDT-SWAP", symbol.strip().upper()):
            return symbol.strip().upper()
        raise ValueError("Only USDT-margined linear swap symbols are supported")

    def fetch_derivatives_metrics(self, symbol: str) -> dict[str, float | int]:
        """Fetch current funding, open interest, order-book depth and liquidation context."""
        instrument_id = self._instrument_id(symbol)
        underlying = instrument_id.removesuffix("-SWAP")

        funding_payload = self._get_json("/api/v5/public/funding-rate", {"instId": instrument_id})
        interest_payload = self._get_json(
            "/api/v5/public/open-interest",
            {"instType": "SWAP", "instId": instrument_id},
        )
        book_payload = self._get_json("/api/v5/market/books", {"instId": instrument_id, "sz": "20"})
        liquidation_payload = self._get_json(
            "/api/v5/public/liquidation-orders",
            {
                "instType": "SWAP",
                "uly": underlying,
                "state": "filled",
                "limit": "100",
            },
        )

        try:
            funding_rows = funding_payload.get("data", [])
            interest_rows = interest_payload.get("data", [])
            book_rows = book_payload.get("data", [])
            liquidation_rows = liquidation_payload.get("data", [])
            if not funding_rows or not interest_rows or not book_rows:
                raise OKXMarketDataError("OKX derivatives response is missing required data")

            funding_rate = Decimal(str(funding_rows[0]["fundingRate"]))
            open_interest = Decimal(str(interest_rows[0].get("oiCcy", interest_rows[0]["oi"])))
            book = book_rows[0]
            bids = book.get("bids", [])
            asks = book.get("asks", [])
            if not bids or not asks:
                raise OKXMarketDataError("OKX order book is missing bid or ask depth")

            bid_notional = sum(Decimal(str(level[0])) * Decimal(str(level[1])) for level in bids)
            ask_notional = sum(Decimal(str(level[0])) * Decimal(str(level[1])) for level in asks)
            total_depth = bid_notional + ask_notional
            if total_depth <= 0:
                raise OKXMarketDataError("OKX order-book depth is zero")

            details = liquidation_rows[0].get("details", []) if liquidation_rows else []
            long_liquidations = sum(
                Decimal(str(item["sz"]))
                for item in details
                if str(item.get("posSide", "")).lower() == "long"
            )
            short_liquidations = sum(
                Decimal(str(item["sz"]))
                for item in details
                if str(item.get("posSide", "")).lower() == "short"
            )
            total_liquidations = long_liquidations + short_liquidations

            if not funding_rate.is_finite() or not open_interest.is_finite() or open_interest < 0:
                raise OKXMarketDataError("OKX returned invalid funding or open-interest values")

            metrics: dict[str, float | int] = {
                "funding_rate": float(funding_rate),
                "open_interest": float(open_interest),
                "order_flow_imbalance": float((bid_notional - ask_notional) / total_depth),
                "liquidation_count": len(details),
            }
            if total_liquidations > 0:
                metrics["liquidation_imbalance"] = float(
                    (short_liquidations - long_liquidations) / total_liquidations
                )
            return metrics
        except (KeyError, ValueError, TypeError, InvalidOperation, ZeroDivisionError) as exc:
            raise OKXMarketDataError(f"Invalid OKX derivatives data: {exc}") from exc


    def fetch_funding_history(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        *,
        max_pages: int = 100,
    ) -> list[FundingRateRecord]:
        """Fetch realized funding settlements in an inclusive UTC time range.

        OKX's `after` cursor requests records older than the supplied
        fundingTime. The first cursor is end + 1 ms; subsequent cursors use
        the oldest timestamp from the preceding page. Mark prices are not
        included because they must be joined from a separate historical feed.
        """
        instrument_id = self._instrument_id(symbol)
        if (
            start.tzinfo is None or start.utcoffset() is None
            or end.tzinfo is None or end.utcoffset() is None
        ):
            raise ValueError("start and end must be timezone-aware")
        start_utc, end_utc = start.astimezone(UTC), end.astimezone(UTC)
        if end_utc < start_utc:
            raise ValueError("end must not precede start")
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
            raise ValueError("max_pages must be a positive integer")

        start_ms = int(start_utc.timestamp() * 1000)
        end_ms = int(end_utc.timestamp() * 1000)
        cursor = end_ms + 1
        records: dict[int, FundingRateRecord] = {}
        reached_start = False

        for page_number in range(max_pages):
            payload = self._get_json(
                "/api/v5/public/funding-rate-history",
                {"instId": instrument_id, "after": str(cursor), "limit": "400"},
            )
            rows = payload.get("data")
            if not isinstance(rows, list):
                raise OKXMarketDataError("OKX funding history response is missing data")
            if not rows:
                reached_start = True
                break

            page_timestamps: list[int] = []
            for row in rows:
                if not isinstance(row, dict):
                    raise OKXMarketDataError("Malformed OKX funding history row")
                try:
                    if row.get("instId") != instrument_id:
                        raise ValueError("funding instrument mismatch")
                    stamp = int(row["fundingTime"])
                    # Historical records represent completed settlements. Prefer
                    # realizedRate; never substitute a prospective fundingRate.
                    rate_text = row.get("realizedRate")
                    if rate_text in (None, ""):
                        raise ValueError("settled realizedRate is missing")
                    rate = Decimal(str(rate_text))
                    if not rate.is_finite():
                        raise ValueError("funding rate is not finite")
                    page_timestamps.append(stamp)
                    if start_ms <= stamp <= end_ms:
                        record = FundingRateRecord(
                            timestamp=datetime.fromtimestamp(stamp / 1000, tz=UTC),
                            rate=rate,
                            symbol=instrument_id,
                            source=self.name,
                        )
                        if stamp in records and records[stamp] != record:
                            raise ValueError("conflicting duplicate funding settlement")
                        records[stamp] = record
                except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError) as exc:
                    raise OKXMarketDataError(f"Invalid OKX funding history data: {exc}") from exc

            if not page_timestamps:
                reached_start = True
                break
            oldest = min(page_timestamps)
            if oldest <= start_ms:
                reached_start = True
                break
            if oldest >= cursor:
                raise OKXMarketDataError("OKX funding pagination cursor did not move backward")
            cursor = oldest

            if page_number == max_pages - 1:
                raise OKXMarketDataError(
                    "OKX funding history exceeded max_pages before reaching requested start"
                )

        if not reached_start and records:
            raise OKXMarketDataError("OKX funding history range may be incomplete")
        return [records[key] for key in sorted(records)]

    def fetch_ohlcv(self, symbol: str, timeframe: str, limit: int = 200) -> list[OHLCV]:
        instrument_id = self._instrument_id(symbol)
        if timeframe not in _INTERVALS:
            raise ValueError(f"Unsupported timeframe: {timeframe}")
        if not 1 <= limit <= 300:
            raise ValueError("limit must be between 1 and 300")

        payload = self._get_json(
            "/api/v5/market/candles",
            {"instId": instrument_id, "bar": _INTERVALS[timeframe], "limit": str(limit)},
        )
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise OKXMarketDataError("OKX candle response is missing data")

        candles: list[OHLCV] = []
        try:
            for row in rows:
                if not isinstance(row, list) or len(row) < 9:
                    raise OKXMarketDataError("Malformed OKX candle row")
                # Ignore the currently-forming candle; only confirmed candles reach agents.
                if str(row[8]) != "1":
                    continue
                timestamp = datetime.fromtimestamp(int(row[0]) / 1000, tz=UTC)
                prices = [Decimal(str(value)) for value in row[1:5]]
                volume = Decimal(str(row[6]))
                if any(not value.is_finite() or value <= 0 for value in prices):
                    raise OKXMarketDataError("OKX returned invalid OHLC prices")
                if not volume.is_finite() or volume < 0:
                    raise OKXMarketDataError("OKX returned invalid volume")
                open_price, high, low, close = prices
                if high < max(open_price, close, low) or low > min(open_price, close, high):
                    raise OKXMarketDataError("OKX returned inconsistent OHLC values")
                candles.append(
                    OHLCV(
                        timestamp=timestamp,
                        open=open_price,
                        high=high,
                        low=low,
                        close=close,
                        volume=volume,
                        symbol=instrument_id,
                        timeframe=timeframe,
                        source=self.name,
                    )
                )
        except (ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise OKXMarketDataError(f"Invalid OKX candle data: {exc}") from exc

        return sorted(candles, key=lambda candle: candle.timestamp)

    def fetch_ohlcv_range(
        self, symbol: str, timeframe: str, start: datetime, end: datetime, *, max_pages: int = 100
    ) -> list[OHLCV]:
        """Fetch confirmed historical candles using OKX's exclusive ``after`` cursor."""
        import time
        instrument_id = self._instrument_id(symbol)
        range_intervals = {
            "1m": ("1m", 60), "3m": ("3m", 180), "5m": ("5m", 300),
            "15m": ("15m", 900), "30m": ("30m", 1800),
            "1h": ("1H", 3600), "2h": ("2H", 7200), "4h": ("4H", 14400),
            "6h": ("6Hutc", 21600), "12h": ("12Hutc", 43200),
            "1d": ("1Dutc", 86400), "1w": ("1Wutc", 604800),
        }
        if timeframe not in range_intervals:
            raise ValueError("unsupported OKX historical timeframe")
        if start.tzinfo is None or start.utcoffset() is None or end.tzinfo is None or end.utcoffset() is None:
            raise ValueError("start and end must be timezone-aware")
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
            raise ValueError("max_pages must be a positive integer")
        start_utc, end_utc = start.astimezone(UTC), end.astimezone(UTC)
        if end_utc < start_utc:
            raise ValueError("end must not precede start")
        bar, seconds = range_intervals[timeframe]
        interval_ms = seconds * 1000
        start_ms, end_ms = int(start_utc.timestamp() * 1000), int(end_utc.timestamp() * 1000)
        if start_ms % interval_ms or end_ms % interval_ms:
            raise ValueError("start and end must align to UTC candle-open boundaries")
        expected = list(range(start_ms, end_ms + 1, interval_ms))
        if len(expected) > max_pages * 100:
            raise ValueError("requested range exceeds max_pages * 100 candles")
        collected: dict[int, OHLCV] = {}
        cursor = end_ms + 1
        for page in range(max_pages):
            payload = self._get_json(
                "/api/v5/market/history-candles",
                {"instId": instrument_id, "bar": bar, "after": str(cursor), "limit": "100"},
            )
            rows = payload.get("data")
            if not isinstance(rows, list):
                raise OKXMarketDataError("OKX history-candles response is missing data")
            if not rows:
                break
            page_stamps: list[int] = []
            for row in rows:
                if not isinstance(row, list) or len(row) < 9:
                    raise OKXMarketDataError("Malformed OKX historical candle row")
                try:
                    stamp = int(row[0])
                    page_stamps.append(stamp)
                    if not start_ms <= stamp <= end_ms or str(row[8]) != "1":
                        continue
                    prices = [Decimal(str(value)) for value in row[1:5]]
                    volume = Decimal(str(row[6]))
                    if any(not value.is_finite() or value <= 0 for value in prices):
                        raise ValueError("invalid OHLC price")
                    if not volume.is_finite() or volume < 0:
                        raise ValueError("invalid volume")
                    op, high, low, close = prices
                    if high < max(op, close, low) or low > min(op, close, high):
                        raise ValueError("inconsistent OHLC values")
                except (ValueError, TypeError, InvalidOperation, OverflowError) as exc:
                    raise OKXMarketDataError(f"Invalid OKX historical candle: {exc}") from exc
                candle = OHLCV(
                    timestamp=datetime.fromtimestamp(stamp / 1000, tz=UTC),
                    open=op, high=high, low=low, close=close, volume=volume,
                    symbol=symbol, timeframe=timeframe, source=self.name,
                )
                if stamp in collected and collected[stamp] != candle:
                    raise OKXMarketDataError("conflicting duplicate candle across pages")
                collected[stamp] = candle
            oldest = min(page_stamps)
            if oldest <= start_ms:
                break
            if oldest >= cursor:
                raise OKXMarketDataError("OKX historical pagination cursor did not move backwards")
            cursor = oldest
            if page + 1 < max_pages:
                time.sleep(0.1)  # 20 requests / 2 seconds public endpoint limit
        else:
            raise OKXMarketDataError("OKX historical pagination exceeded max_pages")
        if sorted(collected) != expected:
            raise OKXMarketDataError(
                f"OKX historical range incomplete: expected {len(expected)} confirmed candles, "
                f"received {len(collected)}"
            )
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        if any(stamp + interval_ms > now_ms for stamp in expected):
            raise OKXMarketDataError("requested range contains an unclosed candle")
        return [collected[stamp] for stamp in expected]
