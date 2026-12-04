"""Read-only Ramzinex wallet snapshot adapter; no trading or wallet-write routes."""
from __future__ import annotations

import json
import hashlib
import threading
import time
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PRIVATE_BASE = "https://ramzinex.com"
PUBLIC_BASE = "https://publicapi.ramzinex.com"
API_PREFIX = "/exchange/api/v1.0/exchange"
USER_AGENT = "AtlasTradingAI-ReadOnly-Treasury/1.0"
_TOKEN_CACHE: dict[str, tuple[str, float]] = {}
_TOKEN_LOCK = threading.Lock()
_TOKEN_TTL_SECONDS = 240


class RamzinexWalletError(RuntimeError):
    """Sanitized wallet API failure; never includes credential or response bodies."""


def _decimal(value, field: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise RamzinexWalletError(f"Ramzinex wallet field unavailable: {field}")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise RamzinexWalletError(f"Ramzinex wallet field invalid: {field}") from None
    if not result.is_finite() or result < 0:
        raise RamzinexWalletError(f"Ramzinex wallet field invalid: {field}")
    return result


def _request_json(url: str, *, method: str = "GET", headers=None, body=None, timeout: float = 8):
    data = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
    request_headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if data is not None:
        request_headers["Content-Type"] = "application/json"
    request_headers.update(headers or {})
    request = Request(url, data=data, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise RamzinexWalletError("Ramzinex response exceeded the size limit")
            payload = json.loads(raw.decode("utf-8"))
    except HTTPError as exc:
        raise RamzinexWalletError(f"Ramzinex private/public API returned HTTP {exc.code}") from None
    except (URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise RamzinexWalletError("Ramzinex API connection failed or returned invalid JSON") from None
    if not isinstance(payload, dict) or payload.get("status") != 0:
        raise RamzinexWalletError("Ramzinex API returned an unsuccessful or malformed response")
    return payload.get("data")


def _login(api_key: str, api_secret: str, *, timeout: float) -> str:
    data = _request_json(
        PRIVATE_BASE + API_PREFIX + "/auth/api_key/getToken",
        method="POST",
        headers={"x-api-key": api_key},
        body={"api_key": api_key, "secret": api_secret},
        timeout=timeout,
    )
    token = data.get("token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token:
        raise RamzinexWalletError("Ramzinex authentication succeeded without a bearer token")
    return token


def _bearer_token(api_key: str, api_secret: str, *, timeout: float, force_refresh=False) -> str:
    cache_key = hashlib.sha256((api_key + "\0" + api_secret).encode()).hexdigest()
    now = time.monotonic()
    with _TOKEN_LOCK:
        cached = _TOKEN_CACHE.get(cache_key)
        if not force_refresh and cached and cached[1] > now:
            return cached[0]
        token = _login(api_key, api_secret, timeout=timeout)
        _TOKEN_CACHE[cache_key] = (token, now + _TOKEN_TTL_SECONDS)
        return token


def fetch_wallet_snapshot(api_key: str, api_secret: str, *, timeout: float = 8) -> dict:
    """Authenticate then read summaryDesktop + public currency metadata only."""
    if not isinstance(api_key, str) or not api_key.strip() or not isinstance(api_secret, str) or not api_secret.strip():
        raise RamzinexWalletError("Ramzinex API key and secret are required")
    if not 0 < timeout <= 20:
        raise ValueError("timeout must be in (0, 20]")

    normalized_key, normalized_secret = api_key.strip(), api_secret.strip()
    token = _bearer_token(normalized_key, normalized_secret, timeout=timeout)
    private_headers = {"Authorization2": f"Bearer {token}", "x-api-key": normalized_key}
    try:
        rows = _request_json(
            PRIVATE_BASE + API_PREFIX + "/users/me/funds/summaryDesktop",
            headers=private_headers,
            timeout=timeout,
        )
    except RamzinexWalletError as exc:
        if "HTTP 401" not in str(exc):
            raise
        token = _bearer_token(normalized_key, normalized_secret, timeout=timeout, force_refresh=True)
        private_headers["Authorization2"] = f"Bearer {token}"
        rows = _request_json(
            PRIVATE_BASE + API_PREFIX + "/users/me/funds/summaryDesktop",
            headers=private_headers,
            timeout=timeout,
        )
    if not isinstance(rows, list):
        raise RamzinexWalletError("Ramzinex wallet summary has an unexpected schema")

    warnings: list[str] = []
    try:
        currencies = _request_json(PUBLIC_BASE + API_PREFIX + "/currencies", timeout=timeout)
        if not isinstance(currencies, list):
            raise RamzinexWalletError("currency metadata has an unexpected schema")
        currency_map = {
            str(item.get("id")): item for item in currencies
            if isinstance(item, dict) and item.get("id") is not None
        }
    except RamzinexWalletError:
        currency_map = {}
        warnings.append("currency_metadata_unavailable_ids_used")

    assets = []
    seen_ids = set()
    for row in rows:
        if not isinstance(row, dict):
            raise RamzinexWalletError("Ramzinex wallet row is malformed")
        currency_id = str(row.get("currency_id", "")).strip()
        if not currency_id or currency_id in seen_ids:
            raise RamzinexWalletError("Ramzinex wallet contains missing or duplicate currency IDs")
        seen_ids.add(currency_id)
        total = _decimal(row.get("total_nr"), "total_nr")
        locked = _decimal(row.get("in_order_nr"), "in_order_nr")
        if locked > total:
            raise RamzinexWalletError("Ramzinex locked balance exceeds total balance")
        available = total - locked
        if total == 0 and locked == 0:
            continue
        meta = currency_map.get(currency_id, {})
        symbol = str(meta.get("symbol") or f"ID:{currency_id}").strip().upper()
        assets.append({
            "currency_id": currency_id,
            "symbol": symbol,
            "name": str(meta.get("name") or symbol),
            "persian_name": str(meta.get("persian_name") or ""),
            "total": format(total, "f"),
            "available": format(available, "f"),
            "locked": format(locked, "f"),
        })

    assets.sort(key=lambda item: (item["symbol"] != "USDT", item["symbol"]))
    if not assets:
        warnings.append("wallet_has_no_nonzero_currency_balances")
    warnings.append("spot_wallet_summary_only_no_verified_futures_equity_margin_or_pnl")
    now = datetime.now(UTC).isoformat()
    return {
        "status": "CONNECTED",
        "mode": "multi_asset_wallet",
        "connected": True,
        "exchange": "Ramzinex",
        "account_id": "Ramzinex account",
        "currency": "MULTI-ASSET",
        "timestamp": now,
        "wallet_assets": assets,
        "wallet_asset_count": len(assets),
        "nonzero_asset_count": len(assets),
        "wallet_balance": None,
        "equity": None,
        "available_balance": None,
        "used_margin": None,
        "unrealized_pnl": None,
        "realized_pnl": None,
        "withdrawable_balance": None,
        "allocated_capital": None,
        "fees_paid": None,
        "funding_paid": None,
        "bots": [],
        "reconciliation_status": "PARTIAL",
        "warnings": warnings,
        "source": "ramzinex_private_summaryDesktop_read_only",
        "read_only": True,
        "dry_run": True,
        "live_trading_enabled": False,
    }
