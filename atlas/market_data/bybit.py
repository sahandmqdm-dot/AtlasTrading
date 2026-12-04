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
        return ProviderCapabilities(futures_ohlcv=True, funding_rate=True, open_interest=True)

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

    def fetch_available_symbols(self) -> list[str]:
        """List active USDT-quoted spot or USDT-settled linear instruments."""
        symbols: set[str] = set()
        cursor = ""
        for _ in range(10):
            params = {"category": self.market_type, "limit": "1000"}
            if self.market_type == "spot":
                params["status"] = "Trading"
            else:
                params["settleCoin"] = "USDT"
            if cursor:
                params["cursor"] = cursor
            payload = self._get_json("/v5/market/instruments-info", params)
            result = payload.get("result", {})
            rows = result.get("list")
            if not isinstance(rows, list):
                raise BybitMarketDataError("Bybit instrument response is missing result.list")
            for row in rows:
                symbol = str(row.get("symbol", "")).upper()
                if (
                    row.get("status") == "Trading"
                    and symbol.endswith("USDT")
                    and re.fullmatch(r"[A-Z0-9]{5,30}", symbol)
                ):
                    if self.market_type == "spot" and row.get("quoteCoin") != "USDT":
                        continue
                    if self.market_type == "linear":
                        if row.get("quoteCoin") != "USDT" or row.get("settleCoin") != "USDT":
                            continue
                        if row.get("contractType") != "LinearPerpetual":
                            continue
                        # Bybit now lists TradFi perpetuals (stocks, ETFs and
                        # commodities) in the linear category. Crypto rows have
                        # an empty symbolType; exclude all explicitly typed RWAs.
                        if str(row.get("symbolType", "") or "").strip():
                            continue
                    symbols.add(symbol)
            next_cursor = str(result.get("nextPageCursor", "") or "")
            if not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        if not symbols:
            raise BybitMarketDataError("Bybit returned no active USDT markets")
        return sorted(symbols)

    def fetch_mark_price(self, symbol: str) -> dict[str, str | float]:
        """Fetch Bybit linear mark/last/index prices with exchange timestamp."""
        if self.market_type != "linear":
            raise ValueError("Mark price is available only for linear futures")
        normalized = symbol.strip().upper().replace("/", "")
        if not re.fullmatch(r"[A-Z0-9]{5,30}", normalized):
            raise ValueError("symbol must contain 5-30 alphanumeric characters")
        payload = self._get_json("/v5/market/tickers", {"category": "linear", "symbol": normalized})
        rows = payload.get("result", {}).get("list")
        if not isinstance(rows, list) or len(rows) != 1:
            raise BybitMarketDataError("Bybit ticker response must contain exactly one instrument")
        row = rows[0]
        try:
            mark = Decimal(str(row["markPrice"]))
            last = Decimal(str(row["lastPrice"]))
            index = Decimal(str(row["indexPrice"]))
            timestamp_ms = int(payload["time"])
            if any(not value.is_finite() or value <= 0 for value in (mark, last, index)):
                raise ValueError("non-positive or non-finite ticker price")
            if timestamp_ms <= 0:
                raise ValueError("invalid exchange timestamp")
            timestamp = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC).isoformat()
        except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise BybitMarketDataError(f"Invalid Bybit mark-price data: {exc}") from exc
        return {
            "symbol": normalized,
            "mark_price": float(mark),
            "last_price": float(last),
            "index_price": float(index),
            "timestamp": timestamp,
            "source": self.name,
        }

    def fetch_current_derivatives_metrics(self, symbol: str) -> dict[str, str | float]:
        """Read current funding and open interest from the linear ticker endpoint.


        Values retain ticker response provenance and exchange timestamp; no history
        is synthesized and spot mode is rejected.
        """
        if self.market_type != "linear":
            raise ValueError("Current derivatives metrics are available only for linear futures")
        normalized = symbol.strip().upper().replace("/", "")
        if not re.fullmatch(r"[A-Z0-9]{5,30}", normalized):
            raise ValueError("symbol must contain 5-30 alphanumeric characters")
        payload = self._get_json("/v5/market/tickers", {"category": "linear", "symbol": normalized})
        rows = payload.get("result", {}).get("list")
        if not isinstance(rows, list) or len(rows) != 1 or rows[0].get("symbol") != normalized:
            raise BybitMarketDataError(
                "Bybit ticker response must contain exactly the requested instrument"
            )
        row = rows[0]
        try:
            funding = Decimal(str(row["fundingRate"]))
            open_interest = Decimal(str(row["openInterest"]))
            timestamp_ms = int(payload["time"])
            if not funding.is_finite() or not open_interest.is_finite() or open_interest < 0:
                raise ValueError("invalid funding rate or open interest")
            if timestamp_ms <= 0:
                raise ValueError("invalid ticker timestamp")
            timestamp = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC).isoformat()
        except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise BybitMarketDataError(f"Invalid Bybit derivatives metrics: {exc}") from exc
        return {
            "symbol": normalized,
            "funding_rate": float(funding),
            "open_interest": float(open_interest),
            "timestamp": timestamp,
            "source": self.name,
        }

    def fetch_funding_rate_history(self, symbol: str, *, limit: int = 100) -> dict[str, float]:
        """Fetch realized funding settlements for linear contracts, keyed by UTC ISO time."""
        if self.market_type != "linear":
            raise ValueError("Funding history is available only for linear futures")
        normalized = symbol.strip().upper().replace("/", "")
        if not re.fullmatch(r"[A-Z0-9]{5,30}", normalized):
            raise ValueError("symbol must contain 5-30 alphanumeric characters")
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        payload = self._get_json(
            "/v5/market/funding/history",
            {"category": "linear", "symbol": normalized, "limit": str(limit)},
        )
        rows = payload.get("result", {}).get("list")
        if not isinstance(rows, list):
            raise BybitMarketDataError("Bybit funding response is missing result.list")
        rates: dict[str, float] = {}
        try:
            for row in rows:
                timestamp_ms = int(row["fundingRateTimestamp"])
                rate = Decimal(str(row["fundingRate"]))
                if timestamp_ms <= 0 or not rate.is_finite():
                    raise ValueError("invalid funding settlement row")
                timestamp = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC).isoformat()
                if timestamp in rates:
                    raise ValueError("duplicate funding settlement timestamp")
                rates[timestamp] = float(rate)
        except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise BybitMarketDataError(f"Invalid Bybit funding data: {exc}") from exc
        return rates

    def fetch_position_tiers(self, symbol: str) -> list[dict[str, float | int | str]]:
        """Fetch Bybit public linear risk tiers for one USDT-settled contract.

        Bybit publishes MMR/IMR as decimal rates (for example 0.0033 means
        0.33%). The adapter preserves them as decimal rates and preserves the
        maintenance-margin deduction required for a tier-aware liquidation
        estimate. No manual/default tier is substituted.
        """
        if self.market_type != "linear":
            raise ValueError("Position risk tiers are available only for linear futures")
        normalized = symbol.strip().upper().replace("/", "")
        if not re.fullmatch(r"[A-Z0-9]{2,25}USDT", normalized):
            raise ValueError("Only USDT-settled linear futures symbols are supported")
        payload = self._get_json(
            "/v5/market/risk-limit",
            {"category": "linear", "symbol": normalized},
        )
        rows = payload.get("result", {}).get("list")
        if not isinstance(rows, list) or not rows:
            raise BybitMarketDataError("Bybit returned no position risk tiers")
        parsed: list[dict[str, float | int | str]] = []
        previous_limit = Decimal("0")
        seen_ids: set[int] = set()
        try:
            for row in rows:
                if not isinstance(row, dict) or str(row.get("symbol", "")).upper() != normalized:
                    raise ValueError("risk tier symbol does not match requested instrument")
                tier_id = int(row["id"])
                limit_value = Decimal(str(row["riskLimitValue"]))
                mmr_pct = Decimal(str(row["maintenanceMargin"]))
                imr_pct = Decimal(str(row["initialMargin"]))
                max_leverage = Decimal(str(row["maxLeverage"]))
                deduction_raw = row.get("mmDeduction")
                deduction = Decimal("0") if deduction_raw in (None, "") else Decimal(str(deduction_raw))
                if tier_id <= 0 or tier_id in seen_ids:
                    raise ValueError("risk tier IDs must be positive and unique")
                if not limit_value.is_finite() or limit_value <= previous_limit:
                    raise ValueError("risk limit values must be finite and strictly increasing")
                if (not mmr_pct.is_finite() or not imr_pct.is_finite()
                        or not Decimal("0") < mmr_pct < Decimal("1")
                        or not Decimal("0") < imr_pct <= Decimal("1")):
                    raise ValueError("invalid Bybit maintenance/initial margin percentage")
                if not max_leverage.is_finite() or max_leverage <= 0:
                    raise ValueError("invalid Bybit maximum leverage")
                if not deduction.is_finite() or deduction < 0:
                    raise ValueError("invalid Bybit maintenance-margin deduction")
                parsed.append({
                    "tier": tier_id,
                    "min_notional": float(previous_limit),
                    "max_notional": float(limit_value),
                    "maintenance_margin_rate": float(mmr_pct),
                    "initial_margin_rate": float(imr_pct),
                    "max_leverage": float(max_leverage),
                    "maintenance_margin_deduction": float(deduction),
                    "maintenance_margin_deduction_verified": deduction_raw not in (None, ""),
                    "symbol": normalized,
                    "source": "bybit_public_risk_limit",
                })
                previous_limit = limit_value
                seen_ids.add(tier_id)
        except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise BybitMarketDataError(f"Invalid Bybit position risk tiers: {exc}") from exc
        return parsed

    def fetch_order_book_snapshot(self, symbol: str, limit: int = 50) -> dict[str, object]:
        """Fetch one Bybit linear top-of-book snapshot with exchange timestamp.

        Only the exchange-provided snapshot timestamp is used. Receive time is
        intentionally not substituted when the venue omits its timestamp.
        """
        if self.market_type != "linear":
            raise ValueError("Order-book snapshots are available only for linear futures")
        normalized = symbol.strip().upper().replace("/", "")
        if not re.fullmatch(r"[A-Z0-9]{5,30}", normalized):
            raise ValueError("symbol must contain 5-30 alphanumeric characters")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be an integer between 1 and 200")
        payload = self._get_json(
            "/v5/market/orderbook",
            {"category": "linear", "symbol": normalized, "limit": str(limit)},
        )
        result = payload.get("result")
        if not isinstance(result, dict) or result.get("s") != normalized:
            raise BybitMarketDataError("Bybit order-book response does not match requested symbol")
        try:
            bids_raw, asks_raw = result["b"], result["a"]
            if not isinstance(bids_raw, list) or not bids_raw or not isinstance(asks_raw, list) or not asks_raw:
                raise ValueError("empty bid or ask side")
            bids = [(Decimal(str(row[0])), Decimal(str(row[1]))) for row in bids_raw]
            asks = [(Decimal(str(row[0])), Decimal(str(row[1]))) for row in asks_raw]
            for levels in (bids, asks):
                if any(not price.is_finite() or not quantity.is_finite() or price <= 0 or quantity <= 0
                       for price, quantity in levels):
                    raise ValueError("non-finite or non-positive order-book level")
                if len({price for price, _ in levels}) != len(levels):
                    raise ValueError("duplicate order-book price level")
            if any(a[0] <= b[0] for a, b in zip(bids, bids[1:])):
                raise ValueError("bids are not strictly descending")
            if any(a[0] >= b[0] for a, b in zip(asks, asks[1:])):
                raise ValueError("asks are not strictly ascending")
            bid, bid_size = bids[0]
            ask, ask_size = asks[0]
            if bid >= ask:
                raise ValueError("crossed or locked order book")
            timestamp_ms = int(result["ts"])
            if timestamp_ms <= 0:
                raise ValueError("invalid exchange snapshot timestamp")
            timestamp = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC)
            mid = (bid + ask) / Decimal("2")
            spread_bps = (ask - bid) / mid * Decimal("10000")
            if not spread_bps.is_finite() or spread_bps <= 0:
                raise ValueError("invalid spread")
        except (KeyError, ValueError, TypeError, IndexError, InvalidOperation, OverflowError) as exc:
            raise BybitMarketDataError(f"Invalid Bybit order-book snapshot: {exc}") from exc
        return {
            "symbol": normalized, "timestamp": timestamp,
            "best_bid": float(bid), "best_ask": float(ask),
            "bid_size": float(bid_size), "ask_size": float(ask_size),
            "mid_price": float(mid), "spread_bps": float(spread_bps),
            "source": "bybit_linear",
            "exchange_timestamp_ms": timestamp_ms,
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
