"""Isolated Bybit Demo Trading client. Never targets the live trading host."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEMO_BASE_URL = "https://api-demo.bybit.com"
TESTNET_BASE_URL = "https://api-testnet.bybit.com"
RECV_WINDOW_MS = 5_000
MAX_ORDER_NOTIONAL_USDT = Decimal("25")
_ALLOWED_PATHS = {
    ("GET", "/v5/account/wallet-balance"),
    ("GET", "/v5/position/list"),
    ("GET", "/v5/order/realtime"),
    ("POST", "/v5/order/create"),
    ("POST", "/v5/order/cancel"),
}


class BybitDemoError(RuntimeError):
    """Sanitized Demo API error; never includes API credentials."""


class BybitDemoClient:
    API_KEY_ENV = "BYBIT_DEMO_API_KEY"
    API_SECRET_ENV = "BYBIT_DEMO_API_SECRET"

    """Small allow-listed V5 client pinned to Bybit's isolated demo host.

    Supports only account/position/order inspection and capped PostOnly limit
    orders. No market orders, leverage changes, withdrawals, transfers or mainnet
    endpoint override are implemented.
    """

    def __init__(self, api_key: str | None = None, api_secret: str | None = None,
                 *, timeout_seconds: float = 6.0):
        self.api_key = (api_key if api_key is not None else os.getenv(self.API_KEY_ENV, "")).strip()
        self.api_secret = (api_secret if api_secret is not None else os.getenv(self.API_SECRET_ENV, "")).strip()
        if not self.api_key or not self.api_secret:
            raise ValueError(f"Set {self.API_KEY_ENV} and {self.API_SECRET_ENV} in the local environment")
        if len(self.api_key) > 128 or len(self.api_secret) > 256:
            raise ValueError("invalid Demo API credential length")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not 0 < timeout_seconds <= 30:
            raise ValueError("timeout_seconds must be in (0, 30]")
        self.timeout_seconds = float(timeout_seconds)

    @property
    def base_url(self) -> str:
        return DEMO_BASE_URL

    @staticmethod
    def _decimal(value: str | int | float, field: str) -> Decimal:
        if isinstance(value, bool):
            raise ValueError(f"{field} must be a positive finite decimal")
        try:
            parsed = Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise ValueError(f"{field} must be a positive finite decimal") from exc
        if not parsed.is_finite() or parsed <= 0:
            raise ValueError(f"{field} must be a positive finite decimal")
        return parsed

    def _signed_request(self, method: str, path: str, *, params: dict[str, Any] | None = None,
                        body: dict[str, Any] | None = None) -> dict[str, Any]:
        verb = method.upper()
        if (verb, path) not in _ALLOWED_PATHS:
            raise ValueError("endpoint is not enabled in the Demo client")
        if verb == "GET":
            query = urlencode(sorted((str(k), str(v)) for k, v in (params or {}).items()))
            payload = query
            data = None
        else:
            if params:
                raise ValueError("POST query parameters are not supported")
            payload = json.dumps(body or {}, ensure_ascii=False, separators=(",", ":"))
            data = payload.encode("utf-8")
        timestamp = str(int(time.time() * 1000))
        recv_window = str(RECV_WINDOW_MS)
        pre_sign = timestamp + self.api_key + recv_window + payload
        signature = hmac.new(self.api_secret.encode(), pre_sign.encode(), hashlib.sha256).hexdigest()
        headers = {
            "X-BAPI-API-KEY": self.api_key,
            "X-BAPI-TIMESTAMP": timestamp,
            "X-BAPI-RECV-WINDOW": recv_window,
            "X-BAPI-SIGN": signature,
            "Accept": "application/json",
            "User-Agent": "AtlasTrading-Demo/1.0",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        url = self.base_url + path + (("?" + payload) if verb == "GET" and payload else "")
        request = Request(url, data=data, headers=headers, method=verb)
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                decoded = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            # Do not retry order creation automatically: a timeout can happen after acceptance.
            raise BybitDemoError(f"Bybit Demo request failed ({type(exc).__name__}); inspect order history before retrying") from exc
        if not isinstance(decoded, dict):
            raise BybitDemoError("Bybit Demo returned a malformed response")
        if decoded.get("retCode") != 0:
            code = decoded.get("retCode", "unknown")
            message = str(decoded.get("retMsg", "API error"))[:240]
            raise BybitDemoError(f"Bybit Demo API error {code}: {message}")
        result = decoded.get("result", {})
        return result if isinstance(result, dict) else {"result": result}

    def wallet_balance(self, *, coin: str = "USDT") -> dict[str, Any]:
        normalized = coin.strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{2,12}", normalized):
            raise ValueError("invalid coin")
        return self._signed_request("GET", "/v5/account/wallet-balance",
                                    params={"accountType": "UNIFIED", "coin": normalized})

    def positions(self, symbol: str) -> dict[str, Any]:
        normalized = symbol.strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{2,30}USDT", normalized):
            raise ValueError("only USDT-settled crypto perpetual symbols are supported")
        return self._signed_request("GET", "/v5/position/list",
                                    params={"category": "linear", "symbol": normalized})

    def order_status(self, symbol: str, *, order_id: str | None = None,
                     order_link_id: str | None = None) -> dict[str, Any]:
        normalized = symbol.strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{2,30}USDT", normalized):
            raise ValueError("only USDT-settled crypto perpetual symbols are supported")
        if bool(order_id) == bool(order_link_id):
            raise ValueError("provide exactly one of order_id or order_link_id")
        params: dict[str, str] = {"category": "linear", "symbol": normalized}
        params["orderId" if order_id else "orderLinkId"] = str(order_id or order_link_id)
        return self._signed_request("GET", "/v5/order/realtime", params=params)

    def open_orders(self, symbol: str) -> dict[str, Any]:
        normalized = symbol.strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{2,30}USDT", normalized):
            raise ValueError("only USDT-settled crypto perpetual symbols are supported")
        return self._signed_request("GET", "/v5/order/realtime",
                                    params={"category": "linear", "symbol": normalized, "openOnly": 0})

    def place_post_only_limit(self, *, symbol: str, side: str, quantity: str | int | float,
                              price: str | int | float, order_link_id: str) -> dict[str, Any]:
        normalized = symbol.strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{2,30}USDT", normalized):
            raise ValueError("only USDT-settled crypto perpetual symbols are supported")
        if side not in {"Buy", "Sell"}:
            raise ValueError("side must be Buy or Sell")
        qty = self._decimal(quantity, "quantity")
        px = self._decimal(price, "price")
        if qty * px > MAX_ORDER_NOTIONAL_USDT:
            raise ValueError(f"Demo order notional exceeds hard cap of {MAX_ORDER_NOTIONAL_USDT} USDT")
        if not isinstance(order_link_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,36}", order_link_id):
            raise ValueError("order_link_id must be 1..36 alphanumeric, underscore or hyphen characters")
        body = {
            "category": "linear", "symbol": normalized, "side": side,
            "orderType": "Limit", "qty": format(qty, "f"), "price": format(px, "f"),
            "timeInForce": "PostOnly", "positionIdx": 0,
            "orderLinkId": order_link_id, "reduceOnly": False,
        }
        return self._signed_request("POST", "/v5/order/create", body=body)

    def cancel_order(self, *, symbol: str, order_id: str | None = None,
                     order_link_id: str | None = None) -> dict[str, Any]:
        normalized = symbol.strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{2,30}USDT", normalized):
            raise ValueError("only USDT-settled crypto perpetual symbols are supported")
        if bool(order_id) == bool(order_link_id):
            raise ValueError("provide exactly one of order_id or order_link_id")
        body: dict[str, str] = {"category": "linear", "symbol": normalized}
        if order_id:
            body["orderId"] = str(order_id)
        else:
            body["orderLinkId"] = str(order_link_id)
        return self._signed_request("POST", "/v5/order/cancel", body=body)


class BybitTestnetClient(BybitDemoClient):
    """Same restricted order surface, pinned to Bybit's separate Testnet host."""

    API_KEY_ENV = "BYBIT_TESTNET_API_KEY"
    API_SECRET_ENV = "BYBIT_TESTNET_API_SECRET"

    @property
    def base_url(self) -> str:
        return TESTNET_BASE_URL
