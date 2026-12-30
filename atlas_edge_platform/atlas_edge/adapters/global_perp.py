"""Read-only public USDT perpetual adapters for Bitget, MEXC and KuCoin."""
from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from .base import AdapterCapabilities, PublicMarketAdapter


class GlobalPerpMarketDataError(RuntimeError):
    pass


def _decimal(value, field, *, positive=True):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise GlobalPerpMarketDataError(f"invalid_{field}") from exc
    if not number.is_finite() or (positive is True and number <= 0) or (positive is False and number < 0):
        raise GlobalPerpMarketDataError(f"invalid_{field}")
    return format(number, "f")


def _levels(rows, *, tuple_index=1):
    if not isinstance(rows, list):
        raise GlobalPerpMarketDataError("orderbook_side_not_list")
    output = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) <= tuple_index:
            raise GlobalPerpMarketDataError("invalid_orderbook_level")
        price = _decimal(row[0], "book_price")
        size = _decimal(row[tuple_index], "book_size", positive=False)
        if Decimal(size) > 0:
            output.append([price, size])
    return output


class _PublicRestAdapter(PublicMarketAdapter):
    timeout = 10.0
    user_agent = "AtlasEdge/0.3 public-market-readonly"

    def _request_json(self, method, url):
        request = Request(
            url,
            method=method,
            headers={"Accept": "application/json", "User-Agent": self.user_agent},
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                if response.status != 200:
                    raise GlobalPerpMarketDataError(f"http_status:{response.status}")
                payload = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GlobalPerpMarketDataError(f"public_request_failed:{self.venue}:{exc}") from exc
        if not isinstance(payload, dict):
            raise GlobalPerpMarketDataError("api_response_not_object")
        return payload

    @staticmethod
    def _validate_book(symbol, bids, asks, timestamp_ms, sequence, source):
        if not bids or not asks:
            raise GlobalPerpMarketDataError("empty_orderbook_side")
        if Decimal(bids[0][0]) >= Decimal(asks[0][0]):
            raise GlobalPerpMarketDataError("crossed_orderbook")
        if timestamp_ms is None or int(timestamp_ms) <= 0:
            raise GlobalPerpMarketDataError("missing_or_invalid_exchange_timestamp")
        return {
            "venue": None,
            "symbol": symbol,
            "market_type": "PERPETUAL",
            "bids": bids,
            "asks": asks,
            "exchange_ts_ms": int(timestamp_ms),
            "sequence": str(sequence) if sequence is not None else None,
            "snapshot_id": str(sequence) if sequence is not None else f"rest:{timestamp_ms}",
            "source": source,
            "sequence_valid": False,
        }


class BitgetPublicAdapter(_PublicRestAdapter):
    venue = "bitget"
    BASE_URL = "https://api.bitget.com"
    capabilities = AdapterCapabilities(
        rest_orderbook=True, websocket_orderbook=True, trades=True,
        candles=True, instruments=True, market_types=("PERPETUAL",), requires_auth=False,
    )

    @staticmethod
    def _symbol(symbol):
        value = str(symbol).strip().upper().replace("/", "").replace("-", "")
        if not value.endswith("USDT") or len(value) <= 4:
            raise ValueError("only_usdt_perpetual_symbols_supported")
        return value

    def fetch_contracts(self):
        url = self.BASE_URL + "/api/v2/mix/market/contracts?productType=USDT-FUTURES"
        payload = self._request_json("GET", url)
        if payload.get("code") != "00000":
            raise GlobalPerpMarketDataError(f"bitget_api_code:{payload.get('code')}")
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise GlobalPerpMarketDataError("bitget_contracts_not_list")
        result = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            symbol = str(row.get("symbol", "")).upper()
            if (
                row.get("quoteCoin") != "USDT"
                or row.get("symbolType") != "perpetual"
                or row.get("symbolStatus") != "normal"
                or not symbol.endswith("USDT")
            ):
                continue
            result.append({
                "venue": self.venue, "symbol": symbol, "market_type": "PERPETUAL",
                "base": row.get("baseCoin"), "quote": "USDT", "settle": "USDT",
                "status": row.get("symbolStatus"), "raw": row,
            })
        return sorted(result, key=lambda item: item["symbol"])

    def fetch_orderbook(self, symbol, limit=100):
        normalized = self._symbol(symbol)
        if not 1 <= int(limit) <= 100:
            raise ValueError("orderbook_limit_out_of_range")
        query = urlencode({
            "symbol": normalized, "productType": "USDT-FUTURES", "limit": str(int(limit)),
        })
        payload = self._request_json("GET", self.BASE_URL + "/api/v2/mix/market/merge-depth?" + query)
        if payload.get("code") != "00000" or not isinstance(payload.get("data"), dict):
            raise GlobalPerpMarketDataError(f"bitget_orderbook_error:{payload.get('code')}")
        return payload["data"]

    def normalize_orderbook(self, symbol, payload):
        normalized = self._symbol(symbol)
        if not isinstance(payload, dict):
            raise GlobalPerpMarketDataError("bitget_orderbook_schema")
        bids = _levels(payload.get("bids"))
        asks = _levels(payload.get("asks"))
        result = self._validate_book(normalized, bids, asks, payload.get("ts"), None, "rest_snapshot")
        result["venue"] = self.venue
        return result


class MexcPublicAdapter(_PublicRestAdapter):
    venue = "mexc"
    BASE_URL = "https://contract.mexc.com"
    capabilities = AdapterCapabilities(
        rest_orderbook=True, websocket_orderbook=True, trades=True,
        candles=True, instruments=True, market_types=("PERPETUAL",), requires_auth=False,
    )

    @staticmethod
    def _symbol(symbol):
        value = str(symbol).strip().upper().replace("/", "_").replace("-", "_")
        if not value.endswith("_USDT") or len(value) <= 5:
            raise ValueError("only_usdt_perpetual_symbols_supported")
        return value

    def fetch_contracts(self):
        payload = self._request_json("GET", self.BASE_URL + "/api/v1/contract/detail")
        rows = payload.get("data")
        if payload.get("success") is not True or not isinstance(rows, list):
            raise GlobalPerpMarketDataError("mexc_contracts_response_invalid")
        result = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if (
                row.get("quoteCoin") != "USDT"
                or row.get("settleCoin") != "USDT"
                or row.get("state") != 0
                or row.get("futureType") != 1
            ):
                continue
            result.append({
                "venue": self.venue, "symbol": self._symbol(row.get("symbol", "")),
                "market_type": "PERPETUAL", "base": row.get("baseCoin"),
                "quote": "USDT", "settle": "USDT", "status": row.get("state"), "raw": row,
            })
        return sorted(result, key=lambda item: item["symbol"])

    def fetch_orderbook(self, symbol, limit=100):
        normalized = self._symbol(symbol)
        if not 1 <= int(limit) <= 1000:
            raise ValueError("orderbook_limit_out_of_range")
        query = urlencode({"limit": str(int(limit))})
        payload = self._request_json(
            "GET", self.BASE_URL + "/api/v1/contract/depth/" + normalized + "?" + query
        )
        if payload.get("success") is not True or not isinstance(payload.get("data"), dict):
            raise GlobalPerpMarketDataError("mexc_orderbook_response_invalid")
        return payload["data"]

    def fetch_depth_commits(self, symbol, limit=1000):
        normalized = self._symbol(symbol)
        if not 1 <= int(limit) <= 1000:
            raise ValueError("mexc_depth_commits_limit_out_of_range")
        url = f"https://contract.mexc.com/api/v1/contract/depth_commits/{normalized}/{int(limit)}"
        payload = self._request_json("GET", url)
        rows = payload.get("data")
        if payload.get("success") is not True or not isinstance(rows, list):
            raise GlobalPerpMarketDataError("mexc_depth_commits_response_invalid")
        if any(not isinstance(row, dict) or int(row.get("version", 0)) <= 0 for row in rows):
            raise GlobalPerpMarketDataError("mexc_depth_commits_row_invalid")
        return rows

    def normalize_orderbook(self, symbol, payload):
        normalized = self._symbol(symbol)
        if not isinstance(payload, dict):
            raise GlobalPerpMarketDataError("mexc_orderbook_schema")
        bids = _levels(payload.get("bids"))
        asks = _levels(payload.get("asks"))
        result = self._validate_book(
            normalized, bids, asks, payload.get("timestamp"), payload.get("version"), "rest_snapshot"
        )
        result["venue"] = self.venue
        return result


class KucoinFuturesPublicAdapter(_PublicRestAdapter):
    venue = "kucoin"
    BASE_URL = "https://api-futures.kucoin.com"
    capabilities = AdapterCapabilities(
        rest_orderbook=True, websocket_orderbook=True, trades=True,
        candles=True, instruments=True, market_types=("PERPETUAL",), requires_auth=False,
    )

    @staticmethod
    def _symbol(symbol):
        value = str(symbol).strip().upper().replace("/", "").replace("-", "")
        if not value.endswith("USDTM") or len(value) <= 5:
            raise ValueError("only_usdt_perpetual_symbols_supported")
        return value

    def fetch_contracts(self):
        payload = self._request_json("GET", self.BASE_URL + "/api/v1/contracts/active")
        rows = payload.get("data")
        if payload.get("code") != "200000" or not isinstance(rows, list):
            raise GlobalPerpMarketDataError("kucoin_contracts_response_invalid")
        result = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if (
                row.get("quoteCurrency") != "USDT"
                or row.get("settleCurrency") != "USDT"
                or row.get("isInverse") is not False
                or row.get("status") != "Open"
                or row.get("expireDate") is not None
            ):
                continue
            result.append({
                "venue": self.venue, "symbol": self._symbol(row.get("symbol", "")),
                "market_type": "PERPETUAL", "base": row.get("baseCurrency"),
                "quote": "USDT", "settle": "USDT", "status": "Trading", "raw": row,
            })
        return sorted(result, key=lambda item: item["symbol"])

    def fetch_orderbook(self, symbol):
        normalized = self._symbol(symbol)
        query = urlencode({"symbol": normalized})
        payload = self._request_json("GET", self.BASE_URL + "/api/v1/level2/snapshot?" + query)
        if payload.get("code") != "200000" or not isinstance(payload.get("data"), dict):
            raise GlobalPerpMarketDataError("kucoin_orderbook_response_invalid")
        return payload["data"]

    def normalize_orderbook(self, symbol, payload):
        normalized = self._symbol(symbol)
        if not isinstance(payload, dict) or payload.get("symbol") != normalized:
            raise GlobalPerpMarketDataError("kucoin_orderbook_schema_or_symbol_mismatch")
        bids = _levels(payload.get("bids"))
        asks = _levels(payload.get("asks"))
        ts = payload.get("ts")
        # KuCoin futures snapshot timestamps are nanoseconds.
        timestamp_ms = int(ts) // 1_000_000 if ts is not None else None
        result = self._validate_book(
            normalized, bids, asks, timestamp_ms, payload.get("sequence"), "rest_snapshot"
        )
        result["venue"] = self.venue
        return result