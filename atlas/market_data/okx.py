"""Read-only OKX V5 linear perpetual market-data adapter."""

from __future__ import annotations

import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from math import isfinite
from time import monotonic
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


class OKXMarketDataError(RuntimeError):
    """Raised when OKX returns invalid or unavailable public market data."""


class OKXTransientMarketDataError(OKXMarketDataError):
    """Raised for retryable upstream transport failures and temporary server errors."""


class _ReceivedPayload(dict):
    __slots__ = ("received_at", "raw_body")

    def __init__(self, payload, received_at, raw_body):
        super().__init__(payload)
        self.received_at = received_at
        self.raw_body = raw_body


def _response_received_at(payload: dict) -> datetime:
    value = getattr(payload, "received_at", None)
    return value if isinstance(value, datetime) else datetime.now(UTC)


class OKXMarketDataProvider(MarketDataProvider):
    """Public, read-only USDT linear-swap candles. No credentials or order methods."""

    name = "okx"

    def __init__(self, timeout_seconds: float = 8.0, base_url: str | None = None) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.timeout_seconds = timeout_seconds
        self.base_url = (base_url or os.getenv("OKX_API_BASE_URL", "https://www.okx.com")).rstrip(
            "/"
        )

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            futures_ohlcv=True,
            funding_rate=True,
            open_interest=True,
            liquidations=True,
            order_book=True,
            public_trades=True,
        )

    def _get_json(self, path: str, params: dict[str, str] | None = None) -> dict:
        query = f"?{urlencode(params)}" if params else ""
        request = Request(
            f"{self.base_url}{path}{query}",
            headers={"User-Agent": "AtlasTrading/0.2", "Accept": "application/json"},
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                raw_body = response.read(8 * 1024 * 1024 + 1)
                received_at = datetime.now(UTC)
                if len(raw_body) > 8 * 1024 * 1024:
                    raise OKXMarketDataError("OKX response exceeded 8 MiB safety limit")
                payload = json.loads(raw_body.decode("utf-8"))
        except HTTPError as exc:
            # A Cloudflare 403 is an access-policy/challenge response, not a
            # transient timeout. Do not hide it behind a generic transport error.
            server = str(exc.headers.get("Server", "")) if exc.headers else ""
            if exc.code == 403 and "cloudflare" in server.lower():
                detail = "access denied by Cloudflare (challenge or regional access policy)"
            elif exc.code == 403:
                detail = "HTTP 403 access denied by upstream"
            else:
                detail = f"HTTP {exc.code} from upstream"
            message = (
                f"OKX public API {detail} for {path}; "
                "verify permitted regional access and provider status"
            )
            error_type = (
                OKXTransientMarketDataError
                if exc.code in {408, 429} or exc.code >= 500
                else OKXMarketDataError
            )
            raise error_type(message) from exc
        except (
            URLError,
            TimeoutError,
            OSError,
            UnicodeDecodeError,
            json.JSONDecodeError,
        ) as exc:
            # Some transport exceptions (notably TimeoutError()) have an empty
            # string representation. Preserve the exception type and an explicit
            # timeout marker so API classification and operational logs stay useful.
            detail = str(exc).strip()
            if isinstance(exc, URLError) and not str(exc.reason or "").strip():
                detail = ""
            detail = detail or (
                "request timed out" if isinstance(exc, TimeoutError)
                else "no transport detail supplied"
            )
            raise OKXTransientMarketDataError(
                f"OKX public API request failed for {path}: "
                f"{type(exc).__name__}: {detail}"
            ) from exc
        if not isinstance(payload, dict) or payload.get("code") != "0":
            code = payload.get("code", "invalid") if isinstance(payload, dict) else "invalid"
            message = (
                payload.get("msg", "invalid response")
                if isinstance(payload, dict)
                else "invalid response"
            )
            raise OKXMarketDataError(f"OKX API error {code}: {message}")
        return _ReceivedPayload(payload, received_at, raw_body)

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

    def clock_health(self, *, max_round_trip_ms: float = 1000.0) -> dict[str, str]:
        """Measure provider clock offset using the local request midpoint.

        This is an operational diagnostic, not a PIT certification. The reported
        uncertainty is at least half the request round-trip time.
        """
        if not isfinite(max_round_trip_ms) or max_round_trip_ms <= 0:
            raise ValueError("max_round_trip_ms must be finite and positive")
        local_start = datetime.now(UTC)
        monotonic_start = monotonic()
        payload = self._get_json("/api/v5/public/time")
        monotonic_end = monotonic()
        local_end = datetime.now(UTC)
        data = payload.get("data")
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            raise OKXMarketDataError("OKX time response is missing a valid data row")
        try:
            provider_timestamp_ms = int(data[0]["ts"])
            if provider_timestamp_ms <= 0:
                raise ValueError("timestamp must be positive")
            provider_time = datetime.fromtimestamp(provider_timestamp_ms / 1000, tz=UTC)
        except (KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
            raise OKXMarketDataError("OKX time response contains an invalid timestamp") from exc

        round_trip_ms = max(0.0, (monotonic_end - monotonic_start) * 1000.0)
        local_midpoint = local_start + (local_end - local_start) / 2
        offset_ms = (provider_time - local_midpoint).total_seconds() * 1000.0
        return {
            "provider": self.name,
            "status": "MEASURED" if round_trip_ms <= max_round_trip_ms else "HIGH_RTT",
            "provider_time": provider_time.isoformat(),
            "local_midpoint": local_midpoint.isoformat(),
            "offset_ms": f"{offset_ms:.3f}",
            "round_trip_ms": f"{round_trip_ms:.3f}",
            "uncertainty_ms": f"{round_trip_ms / 2.0:.3f}",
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

    def fetch_mark_price(self, symbol: str) -> dict[str, str | float]:
        """Fetch exchange mark, last and index prices from their authoritative endpoints."""
        instrument_id = self._instrument_id(symbol)
        index_id = instrument_id.removesuffix("-SWAP")

        # These values are separate OKX data streams/endpoints; the ticker endpoint
        # does not reliably include markPx. Fetch concurrently to reduce scan latency.
        requests = (
            ("mark", "/api/v5/public/mark-price", {"instType": "SWAP", "instId": instrument_id}),
            ("ticker", "/api/v5/market/ticker", {"instId": instrument_id}),
            ("index", "/api/v5/market/index-tickers", {"instId": index_id}),
        )
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="okx-price") as executor:
            futures = {
                name: executor.submit(self._get_json, path, params)
                for name, path, params in requests
            }
            payloads = {name: future.result() for name, future in futures.items()}

        try:
            rows = {name: payload.get("data") for name, payload in payloads.items()}
            if any(not isinstance(items, list) or len(items) != 1 for items in rows.values()):
                raise ValueError("price endpoints must each return exactly one instrument")
            mark_row, ticker_row, index_row = (
                rows[name][0] for name in ("mark", "ticker", "index")
            )
            mark = Decimal(str(mark_row["markPx"]))
            last = Decimal(str(ticker_row["last"]))
            index = Decimal(str(index_row["idxPx"]))
            timestamp_ms = int(mark_row["ts"])
            if any(not value.is_finite() or value <= 0 for value in (mark, last, index)):
                raise ValueError("non-positive or non-finite exchange price")
            if timestamp_ms <= 0:
                raise ValueError("invalid exchange mark-price timestamp")
            timestamp = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC).isoformat()
        except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise OKXMarketDataError(f"Invalid OKX mark/last/index price data: {exc}") from exc
        return {
            "symbol": instrument_id,
            "mark_price": float(mark),
            "last_price": float(last),
            "index_price": float(index),
            "timestamp": timestamp,
            "source": self.name,
        }

    def fetch_derivatives_metrics(self, symbol: str) -> dict[str, float | int | str]:
        """Fetch current funding, open interest, order-book depth and liquidation context."""
        instrument_id = self._instrument_id(symbol)
        underlying = instrument_id.removesuffix("-SWAP")

        requests = (
            ("funding", "/api/v5/public/funding-rate", {"instId": instrument_id}),
            (
                "interest",
                "/api/v5/public/open-interest",
                {"instType": "SWAP", "instId": instrument_id},
            ),
            ("book", "/api/v5/market/books", {"instId": instrument_id, "sz": "20"}),
            (
                "liquidations",
                "/api/v5/public/liquidation-orders",
                {"instType": "SWAP", "uly": underlying, "state": "filled", "limit": "100"},
            ),
        )
        # Independent public endpoints can be fetched in parallel. This keeps the
        # worst-case latency near one timeout window rather than four sequential ones.
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="okx-derivatives") as executor:
            futures = {
                name: executor.submit(self._get_json, path, params)
                for name, path, params in requests
            }
            funding_payload, interest_payload, book_payload, liquidation_payload = (
                futures[name].result() for name in ("funding", "interest", "book", "liquidations")
            )

        try:
            funding_rows = funding_payload.get("data", [])
            interest_rows = interest_payload.get("data", [])
            book_rows = book_payload.get("data", [])
            liquidation_rows = liquidation_payload.get("data", [])
            if not funding_rows or not interest_rows or not book_rows:
                raise OKXMarketDataError("OKX derivatives response is missing required data")

            funding_rate = Decimal(str(funding_rows[0]["fundingRate"]))
            # OKX `oi` is a contract count; `oiCcy` is the base-asset quantity.
            # Never silently fall back across these incompatible units.
            open_interest_raw = interest_rows[0].get("oiCcy")
            if open_interest_raw in (None, ""):
                raise OKXMarketDataError(
                    "OKX base-asset open interest is unavailable; refusing contract-count fallback"
                )
            open_interest = Decimal(str(open_interest_raw))
            book = book_rows[0]
            bids = book.get("bids", [])
            asks = book.get("asks", [])
            if not bids or not asks:
                raise OKXMarketDataError("OKX order book is missing bid or ask depth")

            def parse_depth(levels, *, side):
                parsed = []
                for level in levels:
                    if not isinstance(level, list) or len(level) < 2:
                        raise ValueError("malformed order-book level")
                    price, size = Decimal(str(level[0])), Decimal(str(level[1]))
                    if not price.is_finite() or not size.is_finite() or price <= 0 or size <= 0:
                        raise ValueError("invalid order-book price or size")
                    parsed.append((price, size))
                if side == "bid" and any(
                    parsed[i][0] < parsed[i + 1][0] for i in range(len(parsed) - 1)
                ):
                    raise ValueError("bid levels are not descending")
                if side == "ask" and any(
                    parsed[i][0] > parsed[i + 1][0] for i in range(len(parsed) - 1)
                ):
                    raise ValueError("ask levels are not ascending")
                return parsed

            parsed_bids = parse_depth(bids, side="bid")
            parsed_asks = parse_depth(asks, side="ask")
            if parsed_bids[0][0] >= parsed_asks[0][0]:
                raise OKXMarketDataError("OKX order book is crossed or locked")
            bid_notional = sum(price * size for price, size in parsed_bids)
            ask_notional = sum(price * size for price, size in parsed_asks)
            total_depth = bid_notional + ask_notional
            if not total_depth.is_finite() or total_depth <= 0:
                raise OKXMarketDataError("OKX order-book depth is invalid or zero")

            details = liquidation_rows[0].get("details", []) if liquidation_rows else []
            if not isinstance(details, list):
                raise ValueError("malformed liquidation detail rows")
            long_liquidations = Decimal(0)
            short_liquidations = Decimal(0)
            for item in details:
                if not isinstance(item, dict):
                    raise ValueError("malformed liquidation detail")
                size = Decimal(str(item.get("sz")))
                if not size.is_finite() or size < 0:
                    raise ValueError("invalid liquidation size")
                side = str(item.get("posSide", "")).lower()
                if side == "long":
                    long_liquidations += size
                elif side == "short":
                    short_liquidations += size
            total_liquidations = long_liquidations + short_liquidations

            if (
                not funding_rate.is_finite()
                or not open_interest.is_finite()
                or open_interest < 0
                or not isfinite(float(funding_rate))
                or not isfinite(float(open_interest))
            ):
                raise OKXMarketDataError("OKX returned invalid funding or open-interest values")

            metrics: dict[str, float | int | str] = {
                "funding_rate": float(funding_rate),
                "open_interest": float(open_interest),
                "open_interest_unit": "BASE_ASSET",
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

    def fetch_historical_open_interest(
        self, symbol: str, *, period: str = "1H", limit: int = 100
    ) -> list[dict[str, float | int]]:
        """Fetch public historical OI observations and return them chronologically."""
        if period not in {"5m", "15m", "30m", "1H", "2H", "4H"}:
            raise ValueError("unsupported OKX open-interest period")
        if not 2 <= limit <= 100:
            raise ValueError("limit must be between 2 and 100")
        inst_id = self._instrument_id(symbol)
        payload = self._get_json(
            "/api/v5/rubik/stat/contracts/open-interest-history",
            {"instId": inst_id, "period": period, "limit": str(limit)},
        )
        rows = payload.get("data")
        if not isinstance(rows, list) or len(rows) < 2:
            raise OKXMarketDataError("Insufficient historical open-interest observations")
        parsed = []
        timestamps = set()
        try:
            for row in rows:
                if isinstance(row, list) and len(row) >= 3:
                    ts = int(row[0])
                    oi = Decimal(str(row[2]))
                elif isinstance(row, dict):
                    ts = int(row["ts"])
                    oi = Decimal(str(row.get("oiCcy", row.get("oi"))))
                else:
                    raise ValueError("unsupported historical open-interest row shape")
                if ts <= 0 or not oi.is_finite() or oi <= 0:
                    raise ValueError("invalid historical open-interest row")
                if ts in timestamps:
                    raise ValueError("duplicate historical open-interest timestamp")
                timestamps.add(ts)
                oi_float = float(oi)
                if not isfinite(oi_float):
                    raise ValueError("historical open-interest value overflow")
                parsed.append({"timestamp_ms": ts, "open_interest": oi_float})
        except (KeyError, ValueError, TypeError, InvalidOperation) as exc:
            raise OKXMarketDataError(f"Invalid historical open-interest data: {exc}") from exc
        return sorted(parsed, key=lambda item: item["timestamp_ms"])

    def fetch_open_interest_change(
        self, symbol: str, *, period: str = "1H", limit: int = 24
    ) -> dict[str, float | int]:
        """Return OI percentage change across the fetched historical window."""
        rows = self.fetch_historical_open_interest(symbol, period=period, limit=limit)
        first, last = rows[0], rows[-1]
        change_pct = (last["open_interest"] / first["open_interest"] - 1.0) * 100.0
        return {
            "open_interest_change_pct": change_pct,
            "open_interest_window_start_ms": first["timestamp_ms"],
            "open_interest_window_end_ms": last["timestamp_ms"],
            "open_interest_observations": len(rows),
        }

    def fetch_funding_rate_history(self, symbol: str, *, limit: int = 100) -> dict[str, float]:
        """Return realized funding rates keyed by UTC ISO timestamp for backtests."""
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        inst_id = self._instrument_id(symbol)
        payload = self._get_json(
            "/api/v5/public/funding-rate-history",
            {"instId": inst_id, "limit": str(limit)},
        )
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise OKXMarketDataError("Funding history response is missing data")
        rates: dict[str, float] = {}
        try:
            for row in rows:
                ts = int(row["fundingTime"])
                rate = Decimal(str(row.get("realizedRate", row.get("fundingRate"))))
                if ts <= 0 or not rate.is_finite():
                    raise ValueError("invalid funding history row")
                timestamp = datetime.fromtimestamp(ts / 1000, tz=UTC).isoformat()
                if timestamp in rates:
                    raise ValueError("duplicate funding history timestamp")
                rates[timestamp] = float(rate)
        except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise OKXMarketDataError(f"Invalid funding history data: {exc}") from exc
        return rates

    def fetch_position_tiers(
        self, symbol: str, *, td_mode: str = "isolated"
    ) -> list[dict[str, float | int | str]]:
        """Fetch public OKX maintenance/initial-margin tiers for a linear swap."""
        if td_mode not in {"cross", "isolated"}:
            raise ValueError("td_mode must be cross or isolated")
        inst_id = self._instrument_id(symbol)
        family = inst_id.removesuffix("-SWAP")
        payload = self._get_json(
            "/api/v5/public/position-tiers",
            {"instType": "SWAP", "tdMode": td_mode, "instFamily": family},
        )
        rows = payload.get("data")
        if not isinstance(rows, list) or not rows:
            raise OKXMarketDataError("OKX returned no position risk tiers")
        parsed = []
        try:
            for row in rows:
                parsed.append(
                    {
                        "tier": int(row["tier"]),
                        "min_size": float(Decimal(str(row.get("minSz", "0")))),
                        "max_size": float(Decimal(str(row["maxSz"]))),
                        "maintenance_margin_rate": float(Decimal(str(row["mmr"]))),
                        "initial_margin_rate": float(Decimal(str(row["imr"]))),
                        "max_leverage": float(Decimal(str(row["maxLever"]))),
                        "instrument_family": str(row.get("instFamily") or family),
                        "source": "okx_public_position_tiers",
                    }
                )
        except (KeyError, ValueError, TypeError, InvalidOperation) as exc:
            raise OKXMarketDataError(f"Invalid OKX position tier data: {exc}") from exc
        numeric_fields = (
            "min_size",
            "max_size",
            "maintenance_margin_rate",
            "initial_margin_rate",
            "max_leverage",
        )
        if any(
            row["tier"] <= 0
            or not all(
                isinstance(row[key], (int, float)) and isfinite(float(row[key]))
                for key in numeric_fields
            )
            or row["min_size"] < 0
            or row["max_size"] <= row["min_size"]
            or not 0 < row["maintenance_margin_rate"] < 1
            or not 0 < row["initial_margin_rate"] < 1
            or row["max_leverage"] <= 0
            or row["instrument_family"] != family
            for row in parsed
        ):
            raise OKXMarketDataError("OKX position tiers contain invalid risk bounds")

        ordered = sorted(parsed, key=lambda row: row["min_size"])
        for previous, current in zip(ordered, ordered[1:], strict=False):
            if (
                current["tier"] <= previous["tier"]
                or current["min_size"] <= previous["max_size"]
                or current["max_size"] <= previous["max_size"]
                or current["maintenance_margin_rate"] < previous["maintenance_margin_rate"]
                or current["initial_margin_rate"] < previous["initial_margin_rate"]
                or current["max_leverage"] > previous["max_leverage"]
            ):
                raise OKXMarketDataError("OKX position tiers are overlapping or non-monotonic")
        if len({row["tier"] for row in ordered}) != len(ordered):
            raise OKXMarketDataError("OKX position tiers contain duplicate tier identifiers")
        return ordered

    def fetch_position_tier_observation(
        self, symbol: str, *, td_mode: str = "isolated"
    ) -> dict[str, object]:
        """Capture current public position tiers as a local-only observation.

        OKX does not provide an authoritative source observation timestamp for
        this public response. The result is therefore explicitly ineligible for
        historical PIT replay and carries no fabricated source_event_id.
        """
        if td_mode not in {"cross", "isolated"}:
            raise ValueError("td_mode must be cross or isolated")
        inst_id = self._instrument_id(symbol)
        family = inst_id.removesuffix("-SWAP")
        endpoint = "/api/v5/public/position-tiers"
        payload = self._get_json(
            endpoint,
            {"instType": "SWAP", "tdMode": td_mode, "instFamily": family},
        )
        received_at = _response_received_at(payload)
        rows = payload.get("data")
        if not isinstance(rows, list) or not rows or len(rows) > 500:
            raise OKXMarketDataError("OKX returned no position tiers or exceeded the tier limit")
        previous_tier = 0
        previous_max: Decimal | None = None
        try:
            for index, row in enumerate(rows):
                if not isinstance(row, dict) or str(row.get("instFamily") or family) != family:
                    raise ValueError(f"tier[{index}] instrument family mismatch")
                tier_id = int(row["tier"])
                min_size = Decimal(str(row.get("minSz", "0")))
                max_size = Decimal(str(row["maxSz"]))
                mmr = Decimal(str(row["mmr"]))
                imr = Decimal(str(row["imr"]))
                leverage = Decimal(str(row["maxLever"]))
                values = (min_size, max_size, mmr, imr, leverage)
                if (
                    tier_id <= previous_tier
                    or any(not value.is_finite() for value in values)
                    or min_size < 0
                    or max_size <= min_size
                    or (previous_max is not None and min_size < previous_max)
                    or not Decimal("0") < mmr < Decimal("1")
                    or not Decimal("0") < imr < Decimal("1")
                    or leverage <= 0
                ):
                    raise ValueError(f"tier[{index}] has invalid or unordered risk bounds")
                previous_tier = tier_id
                previous_max = max_size
        except (KeyError, ValueError, TypeError, InvalidOperation, ArithmeticError) as exc:
            raise OKXMarketDataError(f"Invalid OKX local risk-tier observation: {exc}") from exc

        raw_hash = hashlib.sha256(
            json.dumps(
                payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        return {
            "schema": "apex.risk-tier-observation.v1",
            "observation_kind": "LOCAL_CONFIG_OBSERVATION",
            "provider": self.name,
            "symbol": inst_id,
            "endpoint": endpoint,
            "td_mode": td_mode,
            "received_at": received_at.isoformat(),
            "raw_payload_hash": raw_hash,
            "raw_payload": payload,
        }

    def fetch_contract_spec_observation(self, symbol: str) -> dict[str, object]:
        """Capture public linear-swap contract metadata as a local-only observation."""
        inst_id = self._instrument_id(symbol)
        endpoint = "/api/v5/public/instruments"
        payload = self._get_json(
            endpoint, {"instType": "SWAP", "instId": inst_id}
        )
        received_at = _response_received_at(payload)
        rows = payload.get("data")
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise OKXMarketDataError("OKX contract specification is missing or ambiguous")
        row = rows[0]
        try:
            decimals = {
                key: Decimal(str(row[key]))
                for key in ("ctVal", "ctMult", "lotSz", "minSz", "tickSz", "lever")
            }
            if any(not value.is_finite() or value <= 0 for value in decimals.values()):
                raise ValueError("contract specification values must be finite and positive")
            if (
                row.get("instId") != inst_id
                or row.get("instType") != "SWAP"
                or row.get("ctType") != "linear"
                or row.get("settleCcy") != "USDT"
                or row.get("state") != "live"
            ):
                raise ValueError("instrument is not a live USDT-settled linear swap")
            if not row.get("ctValCcy") or not row.get("ctVal"):
                raise ValueError("contract value currency or value is missing")
        except (KeyError, ValueError, TypeError, InvalidOperation) as exc:
            raise OKXMarketDataError(f"Invalid OKX contract specification: {exc}") from exc

        raw_hash = hashlib.sha256(
            json.dumps(
                payload, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        return {
            "schema": "apex.contract-spec-observation.v1",
            "observation_kind": "LOCAL_CONFIG_OBSERVATION",
            "provider": self.name,
            "symbol": inst_id,
            "endpoint": endpoint,
            "received_at": received_at.isoformat(),
            "raw_payload_hash": raw_hash,
            "raw_payload": payload,
        }

    def fetch_contract_value(self, symbol: str) -> float:
        """Return OKX contract value in base-asset units, never account data."""
        inst_id = self._instrument_id(symbol)
        payload = self._get_json(
            "/api/v5/public/instruments",
            {"instType": "SWAP", "instId": inst_id},
        )
        rows = payload.get("data")
        if not isinstance(rows, list) or not rows:
            raise OKXMarketDataError("OKX instrument metadata unavailable")
        try:
            value = Decimal(str(rows[0]["ctVal"]))
            if not value.is_finite() or value <= 0:
                raise ValueError("invalid contract value")
            return float(value)
        except (KeyError, ValueError, TypeError, InvalidOperation) as exc:
            raise OKXMarketDataError(f"Invalid OKX contract metadata: {exc}") from exc

    def fetch_available_symbols(self) -> list[str]:
        """List live USDT-settled linear perpetual swaps from public OKX metadata."""
        payload = self._get_json("/api/v5/public/instruments", {"instType": "SWAP"})
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise OKXMarketDataError("OKX instrument list is missing")
        symbols = set()
        for row in rows:
            inst_id = str(row.get("instId", ""))
            if (
                row.get("state") == "live"
                and row.get("settleCcy") == "USDT"
                and inst_id.endswith("-USDT-SWAP")
            ):
                base = inst_id.removesuffix("-USDT-SWAP")
                if re.fullmatch(r"[A-Z0-9]{2,20}", base):
                    symbols.add(f"{base}USDT")
        if not symbols:
            raise OKXMarketDataError("OKX returned no live USDT linear perpetual symbols")
        return sorted(symbols)

    def fetch_public_trades(self, symbol: str, *, limit: int = 100):
        """Fetch latest public trades for a USDT linear swap."""
        instrument_id = self._instrument_id(symbol)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        payload = self._get_json(
            "/api/v5/market/trades",
            {"instId": instrument_id, "limit": str(limit)},
        )
        received_at = _response_received_at(payload)
        rows = payload.get("data")
        if not isinstance(rows, list) or not rows:
            raise OKXMarketDataError("OKX recent trades response is empty or malformed")
        processed_at = datetime.now(UTC)
        observations = []
        try:
            for row in reversed(rows):
                if not isinstance(row, dict) or str(row.get("instId", "")).upper() != instrument_id:
                    raise ValueError("OKX trade row belongs to a different instrument")
                observations.append(build_trade_observation(
                    source=self.name, instrument=instrument_id, channel="rest_recent_trades",
                    row=row, trade_id=row.get("tradeId"), event_time_ms=row.get("ts"),
                    price=row.get("px"), quantity=row.get("sz"), side=row.get("side"),
                    received_at=received_at, processed_at=processed_at,
                    source_clock="OKX_PUBLIC_TRADE_TS",
                ))
        except (ValueError, TypeError) as exc:
            raise OKXMarketDataError(f"Invalid OKX public trade data: {exc}") from exc
        return tuple(observations)

    def fetch_ohlcv(
        self, symbol: str, timeframe: str, limit: int = 200, *,
        start_time_ms: int | None = None, end_time_ms: int | None = None,
    ) -> list[OHLCV]:
        instrument_id = self._instrument_id(symbol)
        if timeframe not in _INTERVALS:
            raise ValueError(f"Unsupported timeframe: {timeframe}")
        if not 1 <= limit <= 1440:
            raise ValueError("limit must be between 1 and 1440")
        for label, value in (("start_time_ms", start_time_ms), ("end_time_ms", end_time_ms)):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value <= 0
            ):
                raise ValueError(f"{label} must be a positive integer Unix-millisecond timestamp")
        if start_time_ms is not None and end_time_ms is not None and start_time_ms > end_time_ms:
            raise ValueError("start_time_ms must not exceed end_time_ms")

        recent_page_size = min(300, limit)
        historical_page_size = min(100, limit)
        history_cutoff_ms = int(datetime.now(UTC).timestamp() * 1000) - 24 * 60 * 60 * 1000
        collected: dict[int, OHLCV] = {}
        after: str | None = str(end_time_ms + 1) if end_time_ms is not None else None
        seen_cursors: set[str] = set()
        try:
            while len(collected) < limit:
                cursor_ms = int(after) - 1 if after is not None else int(
                    datetime.now(UTC).timestamp() * 1000
                )
                use_history_endpoint = cursor_ms < history_cutoff_ms
                page_size = historical_page_size if use_history_endpoint else recent_page_size
                request_limit = min(page_size, limit - len(collected))
                params = {
                    "instId": instrument_id,
                    "bar": _INTERVALS[timeframe],
                    "limit": str(request_limit),
                }
                if after is not None:
                    params["after"] = after
                endpoint = (
                    "/api/v5/market/history-candles"
                    if use_history_endpoint
                    else "/api/v5/market/candles"
                )
                payload = self._get_json(endpoint, params)
                page_received_at = _response_received_at(payload)
                page_raw_body = getattr(payload, "raw_body", None)
                page_hash = (
                    hashlib.sha256(page_raw_body).hexdigest()
                    if isinstance(page_raw_body, bytes)
                    else hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
                )
                rows = payload.get("data")
                if not isinstance(rows, list):
                    raise OKXMarketDataError("OKX candle response is missing data")
                if not rows:
                    break

                page_timestamps = []
                for row in rows:
                    if not isinstance(row, list) or len(row) < 9:
                        raise OKXMarketDataError("Malformed OKX candle row")
                    timestamp_ms = int(row[0])
                    page_timestamps.append(timestamp_ms)
                    if start_time_ms is not None and timestamp_ms < start_time_ms:
                        continue
                    if end_time_ms is not None and timestamp_ms > end_time_ms:
                        continue
                    # Ignore currently-forming candles; only confirmed rows are returned.
                    if str(row[8]) != "1":
                        continue
                    timestamp = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC)
                    prices = [Decimal(str(value)) for value in row[1:5]]
                    volume = Decimal(str(row[6]))
                    if any(not value.is_finite() or value <= 0 for value in prices):
                        raise OKXMarketDataError("OKX returned invalid OHLC prices")
                    if not volume.is_finite() or volume < 0:
                        raise OKXMarketDataError("OKX returned invalid volume")
                    open_price, high, low, close = prices
                    if high < max(open_price, close, low) or low > min(open_price, close, high):
                        raise OKXMarketDataError("OKX returned inconsistent OHLC values")
                    collected[timestamp_ms] = OHLCV(
                        timestamp=timestamp,
                        open=open_price,
                        high=high,
                        low=low,
                        close=close,
                        volume=volume,
                        symbol=instrument_id,
                        timeframe=timeframe,
                        source=self.name,
                        source_event_id=(
                            f"okx:linear:{instrument_id}:{_INTERVALS[timeframe]}:{timestamp_ms}"
                        ),
                        received_at=page_received_at,
                        processed_at=datetime.now(UTC),
                        timestamp_precision="ms",
                        raw_payload_hash=page_hash,
                        raw_payload=page_raw_body if isinstance(page_raw_body, bytes) else None,
                        source_endpoint=endpoint,
                        timestamp_semantics="CANDLE_OPEN_TIME",
                        source_clock="OKX_CANDLE_OPEN_TIME",
                    )

                oldest_timestamp = min(page_timestamps)
                next_cursor = str(oldest_timestamp)
                if (
                    (start_time_ms is not None and oldest_timestamp <= start_time_ms)
                    or len(rows) < request_limit
                    or next_cursor in seen_cursors
                ):
                    break
                seen_cursors.add(next_cursor)
                after = next_cursor
        except (ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise OKXMarketDataError(f"Invalid OKX candle data: {exc}") from exc

        candles = sorted(collected.values(), key=lambda candle: candle.timestamp)
        return candles[-limit:]
