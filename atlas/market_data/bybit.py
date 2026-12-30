"""Read-only Bybit V5 public market-data adapter."""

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
from atlas.market_data.snapshot import (
    FundingObservation,
    FuturesRiskTier,
    RiskTierSnapshot,
)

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


class _ReceivedPayload(dict):
    __slots__ = ("received_at", "raw_body")

    def __init__(self, payload, received_at, raw_body):
        super().__init__(payload)
        self.received_at = received_at
        self.raw_body = raw_body


def _response_received_at(payload: dict) -> datetime:
    value = getattr(payload, "received_at", None)
    return value if isinstance(value, datetime) else datetime.now(UTC)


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
            return ProviderCapabilities(spot_ohlcv=True, spot_ticker=True, public_trades=True)
        return ProviderCapabilities(futures_ohlcv=True, funding_rate=True, open_interest=True, public_trades=True)

    def _get_json(self, path: str, params: dict[str, str]) -> dict:
        url = f"{self.base_url}{path}?{urlencode(params)}"
        request = Request(
            url,
            headers={"User-Agent": "AtlasTrading/0.1", "Accept": "application/json"},
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                raw_body = response.read()
                received_at = datetime.now(UTC)
                payload = json.loads(raw_body.decode("utf-8"))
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
        return _ReceivedPayload(payload, received_at, raw_body)

    @staticmethod
    def _response_provenance(
        payload: dict, *, endpoint: str, symbol: str
    ) -> dict[str, str | None]:
        """Capture response-level lineage without inventing exchange timestamps."""
        received_at = _response_received_at(payload)
        raw_payload_hash = hashlib.sha256(
            json.dumps(
                payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
        ).hexdigest()
        timestamp_ms = payload.get("time")
        observed_at: str | None = None
        source_event_id: str | None = None
        try:
            parsed_timestamp = int(timestamp_ms)
            if parsed_timestamp > 0:
                observed_at = datetime.fromtimestamp(
                    parsed_timestamp / 1000, tz=UTC
                ).isoformat()
                # The response timestamp is not an exchange-issued event ID.
                # Keep source_event_id unset; callers may retain this clock only
                # as response availability metadata, never as PIT event lineage.
        except (TypeError, ValueError, OverflowError, OSError):
            pass
        return {
            "source_event_id": source_event_id,
            "observed_at": observed_at,
            "received_at": received_at.isoformat(),
            "timestamp_precision": "ms" if observed_at is not None else None,
            "raw_payload_hash": raw_payload_hash,
            "endpoint": endpoint,
            "source_timestamp_kind": "response_time" if observed_at is not None else None,
        }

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
                    if self.market_type == "linear" and row.get("settleCoin") != "USDT":
                        continue
                    symbols.add(symbol)
            next_cursor = str(result.get("nextPageCursor", "") or "")
            if not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        if not symbols:
            raise BybitMarketDataError("Bybit returned no active USDT markets")
        return sorted(symbols)

    def fetch_mark_price(self, symbol: str) -> dict[str, str | Decimal]:
        """Fetch Bybit linear mark/last/index prices with exchange timestamp."""
        if self.market_type != "linear":
            raise ValueError("Mark price is available only for linear futures")
        normalized = symbol.strip().upper().replace("/", "")
        if not re.fullmatch(r"[A-Z0-9]{5,30}", normalized):
            raise ValueError("symbol must contain 5-30 alphanumeric characters")
        endpoint = "/v5/market/tickers"
        payload = self._get_json(endpoint, {"category": "linear", "symbol": normalized})
        provenance = self._response_provenance(
            payload, endpoint=endpoint, symbol=normalized
        )
        rows = payload.get("result", {}).get("list")
        if (
            not isinstance(rows, list)
            or len(rows) != 1
            or not isinstance(rows[0], dict)
            or rows[0].get("symbol") != normalized
        ):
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
            "mark_price": mark,
            "last_price": last,
            "index_price": index,
            "timestamp": timestamp,
            "source": self.name,
            **provenance,
        }

    def fetch_current_derivatives_metrics(self, symbol: str) -> dict[str, str | Decimal]:
        """Read current funding and open interest from the linear ticker endpoint.


        Values retain ticker response provenance and exchange timestamp; no history
        is synthesized and spot mode is rejected.
        """
        if self.market_type != "linear":
            raise ValueError("Current derivatives metrics are available only for linear futures")
        normalized = symbol.strip().upper().replace("/", "")
        if not re.fullmatch(r"[A-Z0-9]{5,30}", normalized):
            raise ValueError("symbol must contain 5-30 alphanumeric characters")
        endpoint = "/v5/market/tickers"
        payload = self._get_json(endpoint, {"category": "linear", "symbol": normalized})
        provenance = self._response_provenance(
            payload, endpoint=endpoint, symbol=normalized
        )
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
            "funding_rate": funding,
            "open_interest": open_interest,
            "timestamp": timestamp,
            "source": self.name,
            **provenance,
        }

    def fetch_funding_observations(
        self, symbol: str, *, limit: int = 100
    ) -> tuple[FundingObservation, ...]:
        """Fetch realized settlements with per-row timestamps and response lineage."""
        if self.market_type != "linear":
            raise ValueError("Funding history is available only for linear futures")
        normalized = symbol.strip().upper().replace("/", "")
        if not re.fullmatch(r"[A-Z0-9]{5,30}", normalized):
            raise ValueError("symbol must contain 5-30 alphanumeric characters")
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        endpoint = "/v5/market/funding/history"
        payload = self._get_json(
            endpoint,
            {"category": "linear", "symbol": normalized, "limit": str(limit)},
        )
        received_at = _response_received_at(payload)
        response_provenance = self._response_provenance(
            payload, endpoint=endpoint, symbol=normalized
        )
        response_observed_at = (
            datetime.fromisoformat(response_provenance["observed_at"])
            if response_provenance["observed_at"] else None
        )
        rows = payload.get("result", {}).get("list")
        if not isinstance(rows, list):
            raise BybitMarketDataError("Bybit funding response is missing result.list")
        observations: list[FundingObservation] = []
        seen: set[str] = set()
        try:
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("funding settlement row must be an object")
                timestamp_ms = int(row["fundingRateTimestamp"])
                rate = Decimal(str(row["fundingRate"]))
                if timestamp_ms <= 0 or not rate.is_finite():
                    raise ValueError("invalid funding settlement row")
                observed_at = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC)
                timestamp = observed_at.isoformat()
                if timestamp in seen:
                    raise ValueError("duplicate funding settlement timestamp")
                seen.add(timestamp)
                # Derived row key, not an exchange-issued event identifier.
                source_event_id = f"bybit:linear:{normalized}:funding-settlement:{timestamp_ms}"
                observations.append(
                    FundingObservation(
                        provider=self.name,
                        symbol=normalized,
                        rate=rate,
                        observed_at=observed_at,
                        received_at=received_at,
                        source_event_id=source_event_id,
                        timestamp_precision="ms",
                        raw_payload_hash=response_provenance["raw_payload_hash"],
                        response_observed_at=response_observed_at,
                    )
                )
        except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise BybitMarketDataError(f"Invalid Bybit funding data: {exc}") from exc
        return tuple(observations)

    def fetch_funding_rate_history(self, symbol: str, *, limit: int = 100) -> dict[str, float]:
        """Backward-compatible mapping view over provenance-rich funding observations."""
        return {
            observation.observed_at.isoformat(): float(observation.rate)
            for observation in self.fetch_funding_observations(symbol, limit=limit)
        }

    def fetch_risk_tier_snapshot(self, symbol: str) -> RiskTierSnapshot:
        """Fetch authoritative Bybit linear risk-limit tiers for one contract."""
        if self.market_type != "linear":
            raise ValueError("Risk tiers are available only for linear futures")
        normalized = symbol.strip().upper().replace("/", "")
        if not re.fullmatch(r"[A-Z0-9]{5,30}", normalized):
            raise ValueError("symbol must contain 5-30 alphanumeric characters")
        endpoint = "/v5/market/risk-limit"
        payload = self._get_json(
            endpoint,
            {"category": "linear", "symbol": normalized},
        )
        received_at = datetime.now(UTC)
        raw_payload_hash = hashlib.sha256(
            json.dumps(
                payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
        ).hexdigest()
        result = payload.get("result", {})
        rows = result.get("list") if isinstance(result, dict) else None
        if not isinstance(rows, list) or not rows:
            raise BybitMarketDataError("Bybit returned no risk tiers")
        try:
            selected = [
                row for row in rows if isinstance(row, dict) and row.get("symbol") == normalized
            ]
            if not selected:
                raise ValueError("risk tiers do not match the requested symbol")
            selected.sort(key=lambda row: int(row["id"]))
            tiers: list[FuturesRiskTier] = []
            floor = Decimal("0")
            previous_id = 0
            for row in selected:
                tier_id = int(row["id"])
                cap = Decimal(str(row["riskLimitValue"]))
                mmr = Decimal(str(row["maintenanceMargin"]))
                deduction = Decimal(str(row["mmDeduction"]))
                leverage = Decimal(str(row["maxLeverage"]))
                if tier_id <= previous_id:
                    raise ValueError("risk tier IDs are not strictly increasing")
                if not cap.is_finite() or cap <= floor:
                    raise ValueError("risk tier notional caps are invalid or unordered")
                if not mmr.is_finite() or not Decimal("0") < mmr < Decimal("1"):
                    raise ValueError("risk tier maintenance margin is invalid")
                if not deduction.is_finite() or deduction < 0:
                    raise ValueError("risk tier maintenance deduction is invalid")
                if not leverage.is_finite() or leverage <= 0:
                    raise ValueError("risk tier maximum leverage is invalid")
                tiers.append(
                    FuturesRiskTier(
                        tier=tier_id,
                        min_notional=floor,
                        max_notional=cap,
                        maintenance_margin_rate=mmr,
                        max_leverage=leverage,
                        source=self.name,
                        maintenance_margin_deduction=deduction,
                    )
                )
                floor = cap
                previous_id = tier_id
            # Bybit's risk-limit response currently supplies no authoritative
            # observation timestamp. Do not substitute local receipt time.
            return RiskTierSnapshot(
                provider=self.name,
                symbol=normalized,
                tiers=tuple(tiers),
                observed_at=None,
                received_at=received_at,
                source_event_id=None,
                raw_payload_hash=raw_payload_hash,
                endpoint=endpoint,
            )
        except (KeyError, ValueError, TypeError, InvalidOperation, ArithmeticError) as exc:
            raise BybitMarketDataError(f"Invalid Bybit risk-tier data: {exc}") from exc

    def fetch_risk_tiers(self, symbol: str) -> tuple[FuturesRiskTier, ...]:
        """Backward-compatible tier tuple; use fetch_risk_tier_snapshot for lineage."""
        return self.fetch_risk_tier_snapshot(symbol).tiers

    def fetch_public_trades(self, symbol: str, *, limit: int | None = None):
        """Fetch recent public trades for this adapter's configured market."""
        normalized = symbol.strip().upper().replace("/", "")
        if not re.fullmatch(r"[A-Z0-9]{5,30}", normalized):
            raise ValueError("symbol must contain 5-30 alphanumeric characters")
        maximum = 60 if self.market_type == "spot" else 1000
        selected_limit = maximum if limit is None else limit
        if isinstance(selected_limit, bool) or not isinstance(selected_limit, int) or not 1 <= selected_limit <= maximum:
            raise ValueError(f"limit must be between 1 and {maximum}")
        payload = self._get_json(
            "/v5/market/recent-trade",
            {"category": self.market_type, "symbol": normalized, "limit": str(selected_limit)},
        )
        received_at = _response_received_at(payload)
        rows = payload.get("result", {}).get("list")
        if not isinstance(rows, list) or not rows:
            raise BybitMarketDataError("Bybit recent trades response is empty or malformed")
        processed_at = datetime.now(UTC)
        observations = []
        try:
            # REST recent-trade endpoints return newest first; reverse only the
            # provider sequence so the canonical stream is chronological.
            for row in reversed(rows):
                if not isinstance(row, dict) or str(row.get("symbol", "")).upper() != normalized:
                    raise ValueError("Bybit trade row belongs to a different instrument")
                observations.append(build_trade_observation(
                    source=self.name, instrument=normalized, channel="rest_recent_trades",
                    row=row, trade_id=row.get("execId"), event_time_ms=row.get("time"),
                    price=row.get("price"), quantity=row.get("size"), side=row.get("side"),
                    received_at=received_at, processed_at=processed_at,
                    source_clock="BYBIT_PUBLIC_TRADE_TIME",
                ))
        except (ValueError, TypeError) as exc:
            raise BybitMarketDataError(f"Invalid Bybit public trade data: {exc}") from exc
        return tuple(observations)

    def fetch_ohlcv(
        self, symbol: str, timeframe: str, limit: int = 200, *,
        start_time_ms: int | None = None, end_time_ms: int | None = None,
    ) -> list[OHLCV]:
        normalized_symbol = symbol.strip().upper().replace("/", "")
        if not re.fullmatch(r"[A-Z0-9]{5,30}", normalized_symbol):
            raise ValueError("symbol must contain 5-30 alphanumeric characters")
        if timeframe not in _INTERVALS:
            raise ValueError(f"Unsupported timeframe: {timeframe}")
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")

        for label, value in (("start_time_ms", start_time_ms), ("end_time_ms", end_time_ms)):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value <= 0):
                raise ValueError(f"{label} must be a positive integer Unix-millisecond timestamp")
        if start_time_ms is not None and end_time_ms is not None and start_time_ms > end_time_ms:
            raise ValueError("start_time_ms must not exceed end_time_ms")
        params = {
            "category": self.market_type,
            "symbol": normalized_symbol,
            "interval": _INTERVALS[timeframe],
            "limit": str(limit),
        }
        if start_time_ms is not None:
            params["start"] = str(start_time_ms)
        if end_time_ms is not None:
            params["end"] = str(end_time_ms)
        endpoint = "/v5/market/kline"
        payload = self._get_json(endpoint, params)
        received_at = _response_received_at(payload)
        raw_body = getattr(payload, "raw_body", None)
        raw_payload_hash = (
            hashlib.sha256(raw_body).hexdigest()
            if isinstance(raw_body, bytes)
            else hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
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
                        source_event_id=(
                            f"bybit:{self.market_type}:{normalized_symbol}:"
                            f"{_INTERVALS[timeframe]}:{int(row[0])}"
                        ),
                        received_at=received_at,
                        processed_at=datetime.now(UTC),
                        timestamp_precision="ms",
                        raw_payload_hash=raw_payload_hash,
                        raw_payload=raw_body if isinstance(raw_body, bytes) else None,
                        source_endpoint=endpoint,
                        timestamp_semantics="CANDLE_OPEN_TIME",
                        source_clock="BYBIT_KLINE_OPEN_TIME",
                    )
                )
        except (ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise BybitMarketDataError(f"Invalid Bybit kline data: {exc}") from exc

        return sorted(candles, key=lambda candle: candle.timestamp)
