"""Read-only Gate.io USDT perpetual market-data adapter for Atlas Edge."""
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .base import AdapterCapabilities, PublicMarketAdapter


_SYMBOL_RE = re.compile(r"^[\w.-]{1,60}_USDT$", re.UNICODE)
_INTERVALS = {"10s", "1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d", "7d"}


class GateMarketDataError(RuntimeError):
    """Raised when Gate public futures data is unavailable or malformed."""


class GatePublicAdapter(PublicMarketAdapter):
    venue = "gate"
    capabilities = AdapterCapabilities(
        rest_orderbook=True,
        websocket_orderbook=False,
        trades=True,
        candles=True,
        instruments=True,
        market_types=("PERPETUAL",),
        requires_auth=False,
    )

    def __init__(self, base_url="https://api.gateio.ws/api/v4", timeout=10.0):
        if timeout <= 0:
            raise ValueError("timeout_must_be_positive")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    @staticmethod
    def _symbol(symbol):
        normalized = str(symbol).strip().upper().replace("/", "_").replace("-", "_")
        if normalized.endswith("USDT") and "_" not in normalized:
            normalized = normalized[:-4] + "_USDT"
        if not _SYMBOL_RE.fullmatch(normalized):
            raise ValueError("only_usdt_perpetual_symbols_supported")
        return normalized

    @staticmethod
    def _decimal(value, field, *, positive=True):
        try:
            number = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise GateMarketDataError(f"invalid_{field}") from exc
        if (
            not number.is_finite()
            or (positive is True and number <= 0)
            or (positive is False and number < 0)
        ):
            raise GateMarketDataError(f"invalid_{field}")
        return number

    def _get_json(self, path, params=None):
        query = "?" + urlencode(params) if params else ""
        request = Request(
            self.base_url + path + query,
            headers={
                "Accept": "application/json",
                "User-Agent": "AtlasEdge/0.2 read-only",
                "X-Gate-Size-Decimal": "1",
            },
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GateMarketDataError(f"gate_request_failed:{path}:{exc}") from exc
        if isinstance(payload, dict) and payload.get("label"):
            raise GateMarketDataError(
                f"gate_api_error:{payload.get('label')}:{payload.get('message', '')}"
            )
        return payload

    def fetch_contracts(self):
        rows = self._get_json("/futures/usdt/contracts")
        if not isinstance(rows, list):
            raise GateMarketDataError("contracts_response_not_list")
        result = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            symbol = str(row.get("name", "")).upper()
            if not _SYMBOL_RE.fullmatch(symbol):
                continue
            if row.get("status") != "trading" or row.get("in_delisting") is not False:
                continue
            # Gate's /futures/usdt/contracts endpoint already scopes USDT-settled
            # perpetuals. contract_type is the underlying asset class, not a
            # product-type filter (e.g. stocks, indices, metals, forex).
            asset_class = str(row.get("contract_type") or "unknown").strip().lower()
            if row.get("type") != "direct":
                continue
            multiplier = self._decimal(row.get("quanto_multiplier"), "quanto_multiplier")
            result.append({
                "venue": self.venue,
                "symbol": symbol,
                "market_type": "PERPETUAL",
                "settle_currency": "USDT",
                "base_currency": symbol[:-5],
                "contract_type": row.get("type"),
                "contract_orientation": row.get("type"),
                "asset_class": asset_class,
                "quanto_multiplier": format(multiplier, "f"),
                "status": row.get("status"),
                "in_delisting": False,
                "price_tick": row.get("order_price_round"),
                "size_step": row.get("order_size_min"),
                "enable_decimal": bool(row.get("enable_decimal", False)),
                "funding_interval_seconds": row.get("funding_interval"),
                "raw": row,
            })
        return sorted(result, key=lambda item: item["symbol"])

    def fetch_tickers(self):
        rows = self._get_json("/futures/usdt/tickers")
        if not isinstance(rows, list):
            raise GateMarketDataError("tickers_response_not_list")
        return [row for row in rows if isinstance(row, dict) and _SYMBOL_RE.fullmatch(
            str(row.get("contract", "")).upper()
        )]

    def fetch_ticker(self, symbol):
        normalized = self._symbol(symbol)
        rows = self._get_json("/futures/usdt/tickers", {"contract": normalized})
        if not isinstance(rows, list) or len(rows) != 1:
            raise GateMarketDataError("ticker_response_mismatch")
        row = rows[0]
        if row.get("contract") != normalized:
            raise GateMarketDataError("ticker_symbol_mismatch")
        return row

    def fetch_market_metrics(self, symbol, contract=None):
        normalized = self._symbol(symbol)
        contract = contract or next(
            (item for item in self.fetch_contracts() if item["symbol"] == normalized), None
        )
        if contract is None:
            raise GateMarketDataError("active_contract_not_found")
        ticker = self.fetch_ticker(normalized)
        return {
            "venue": self.venue,
            "symbol": normalized,
            "market_type": "PERPETUAL",
            "last_price": format(self._decimal(ticker.get("last"), "last_price"), "f"),
            "mark_price": format(self._decimal(ticker.get("mark_price"), "mark_price"), "f"),
            "index_price": format(self._decimal(ticker.get("index_price"), "index_price"), "f"),
            "funding_rate": str(self._decimal(ticker.get("funding_rate"), "funding_rate", positive=None)),
            "open_interest_contracts": str(self._decimal(ticker.get("total_size"), "open_interest", positive=False)),
            "quanto_multiplier": contract["quanto_multiplier"],
            "volume_24h_quote": ticker.get("volume_24h_quote"),
            "change_percentage_24h": ticker.get("change_percentage"),
            "funding_interval_seconds": contract.get("funding_interval_seconds"),
            "exchange_timestamp_ms": None,
            "raw": ticker,
        }

    def fetch_orderbook(self, symbol, limit=50):
        normalized = self._symbol(symbol)
        if not 1 <= int(limit) <= 100:
            raise ValueError("orderbook_limit_out_of_range")
        return self._get_json(
            "/futures/usdt/order_book",
            {"contract": normalized, "limit": str(int(limit)), "with_id": "true"},
        )

    def normalize_orderbook(self, symbol, payload):
        normalized = self._symbol(symbol)
        if not isinstance(payload, dict) or not isinstance(payload.get("bids"), list) or not isinstance(payload.get("asks"), list):
            raise GateMarketDataError("orderbook_schema_mismatch")

        def levels(rows, reverse):
            parsed = []
            for row in rows:
                if not isinstance(row, dict):
                    raise GateMarketDataError("invalid_orderbook_level")
                price = self._decimal(row.get("p"), "book_price")
                size = self._decimal(row.get("s"), "book_size", positive=False)
                if size == 0:
                    continue
                parsed.append([format(price, "f"), format(size, "f")])
            parsed.sort(key=lambda level: Decimal(level[0]), reverse=reverse)
            return parsed

        bids, asks = levels(payload["bids"], True), levels(payload["asks"], False)
        if not bids or not asks:
            raise GateMarketDataError("empty_orderbook_side")
        if Decimal(bids[0][0]) >= Decimal(asks[0][0]):
            raise GateMarketDataError("crossed_orderbook")
        # "update" is the exchange book-change timestamp; "current" is
        # response generation time and is only a fallback when update is absent.
        stamp = payload.get("update", payload.get("current"))
        timestamp_ms = int(Decimal(str(stamp)) * 1000) if stamp is not None else None
        if timestamp_ms is not None and timestamp_ms <= 0:
            raise GateMarketDataError("invalid_orderbook_timestamp")
        return {
            "venue": self.venue,
            "symbol": normalized,
            "market_type": "PERPETUAL",
            "bids": bids,
            "asks": asks,
            "exchange_ts_ms": timestamp_ms,
            "sequence": str(payload.get("id")) if payload.get("id") is not None else None,
            "source": "rest_snapshot",
        }

    def fetch_candles(self, symbol, interval="1m", limit=200):
        normalized = self._symbol(symbol)
        if interval not in _INTERVALS:
            raise ValueError("unsupported_gate_interval")
        if not 1 <= int(limit) <= 2000:
            raise ValueError("candle_limit_out_of_range")
        rows = self._get_json(
            "/futures/usdt/candlesticks",
            {"contract": normalized, "interval": interval, "limit": str(int(limit))},
        )
        if not isinstance(rows, list):
            raise GateMarketDataError("candles_response_not_list")
        parsed = []
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                raise GateMarketDataError("invalid_candle_row")
            try:
                timestamp = int(row["t"])
                values = {
                    key: self._decimal(row[key], f"candle_{key}")
                    for key in ("o", "h", "l", "c")
                }
                volume = self._decimal(row.get("v", "0"), "candle_volume", positive=False)
            except (KeyError, TypeError, ValueError) as exc:
                raise GateMarketDataError("invalid_candle_data") from exc
            if timestamp <= 0 or timestamp in seen:
                raise GateMarketDataError("invalid_or_duplicate_candle_timestamp")
            if values["h"] < max(values["o"], values["l"], values["c"]) or values["l"] > min(values["o"], values["h"], values["c"]):
                raise GateMarketDataError("inconsistent_candle_ohlc")
            seen.add(timestamp)
            parsed.append({
                "venue": self.venue,
                "symbol": normalized,
                "market_type": "PERPETUAL",
                "timestamp_seconds": timestamp,
                "open": format(values["o"], "f"),
                "high": format(values["h"], "f"),
                "low": format(values["l"], "f"),
                "close": format(values["c"], "f"),
                "volume_contracts": format(volume, "f"),
                "raw": row,
            })
        return sorted(parsed, key=lambda item: item["timestamp_seconds"])