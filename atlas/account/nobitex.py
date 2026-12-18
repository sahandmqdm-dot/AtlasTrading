"""Read-only Nobitex Margin account authentication and adapter.

No order, transfer, withdrawal, or account-mutation methods are exposed.
Credentials are loaded from environment variables and never serialized.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

BASE_URL = "https://apiv2.nobitex.ir"
_ALLOWED_ENDPOINTS = {
    ("POST", "/users/wallets/list"),
    ("GET", "/positions/list"),
    ("GET", "/margin/v2/delegation-limit"),
}


class NobitexAccountError(RuntimeError):
    """Sanitized account API failure with a stable machine-readable code."""

    def __init__(self, code: str, status: int | None = None) -> None:
        self.code = code
        self.status = status
        super().__init__(f"Nobitex account request failed: {code}")


@dataclass(frozen=True, slots=True)
class NobitexAuthConfig:
    api_key_env: str = "NOBITEX_API_KEY"
    private_key_env: str = "NOBITEX_API_PRIVATE_KEY"
    base_url: str = BASE_URL
    timeout_seconds: float = 10.0
    signature_padding: bool = True

    def __post_init__(self) -> None:
        if not self.api_key_env or not self.private_key_env:
            raise ValueError("credential environment variable names are required")
        if (
            not isinstance(self.timeout_seconds, (int, float))
            or isinstance(self.timeout_seconds, bool)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be positive")
        parsed = urlsplit(self.base_url)
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("private account transport URL has an invalid port") from exc
        if (
            parsed.scheme != "https"
            or parsed.hostname != "apiv2.nobitex.ir"
            or port not in (None, 443)
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("private account transport must target the official Nobitex API host")


def _load_private_key(raw: str):
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import load_pem_private_key
    except ImportError as exc:
        raise NobitexAccountError("CRYPTOGRAPHY_DEPENDENCY_MISSING") from exc
    value = raw.strip()
    try:
        if "-----BEGIN" in value:
            key = load_pem_private_key(value.encode("utf-8"), password=None)
            if not isinstance(key, Ed25519PrivateKey):
                raise ValueError("wrong key type")
            return key
        padded = value + "=" * (-len(value) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        if len(decoded) not in (32, 64):
            raise ValueError("invalid Ed25519 private key length")
        return Ed25519PrivateKey.from_private_bytes(decoded[:32])
    except Exception as exc:
        raise NobitexAccountError("PRIVATE_KEY_INVALID") from exc


class NobitexSigner:
    """Signs the exact timestamp + method + request-target + serialized body."""

    def __init__(self, api_key: str, private_key: str, *, signature_padding: bool = True):
        if not api_key or not private_key:
            raise NobitexAccountError("CREDENTIALS_MISSING")
        self._api_key = api_key
        self._private_key = _load_private_key(private_key)
        self._signature_padding = signature_padding

    def headers(
        self, timestamp: str, method: str, request_target: str, raw_body: str
    ) -> dict[str, str]:
        message = (timestamp + method.upper() + request_target + raw_body).encode("utf-8")
        signature = base64.urlsafe_b64encode(self._private_key.sign(message)).decode("ascii")
        if not self._signature_padding:
            signature = signature.rstrip("=")
        return {
            "Nobitex-Key": self._api_key,
            "Nobitex-Timestamp": timestamp,
            "Nobitex-Signature": signature,
        }


class _NoRedirectHandler(HTTPRedirectHandler):
    """Never forward signed account headers through an HTTP redirect."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class NobitexPrivateHTTP:
    """Allow-listed private read transport. POST is allowed only for wallet listing."""

    def __init__(
        self,
        config: NobitexAuthConfig,
        *,
        environ: dict[str, str] | None = None,
        opener: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        env = os.environ if environ is None else environ
        api_key, private_key = env.get(config.api_key_env), env.get(config.private_key_env)
        self._signer = NobitexSigner(
            api_key or "", private_key or "", signature_padding=config.signature_padding
        )
        self._config = config
        # Signed credentials must not be routed through ambient proxy settings or
        # forwarded to a redirect target. Tests may inject a deterministic opener.
        self._opener = (
            opener
            if opener is not None
            else build_opener(ProxyHandler({}), _NoRedirectHandler()).open
        )
        self._clock = clock

    def request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        verb = method.upper()
        if (verb, path) not in _ALLOWED_ENDPOINTS:
            raise NobitexAccountError("PRIVATE_ENDPOINT_NOT_ALLOWLISTED")
        if query and any(value is None for value in query.values()):
            raise NobitexAccountError("QUERY_PARAMETER_INVALID")
        request_target = path + (("?" + urlencode(query)) if query else "")
        raw_body = (
            json.dumps(body, separators=(",", ":"), ensure_ascii=False) if body is not None else ""
        )
        now_value = self._clock()
        if not isinstance(now_value, (int, float)) or isinstance(now_value, bool) or now_value <= 0:
            raise NobitexAccountError("LOCAL_CLOCK_INVALID")
        now = int(now_value)
        headers = {
            "User-Agent": "AtlasTrading/1.0",
            "Accept": "application/json",
            **self._signer.headers(str(now), verb, request_target, raw_body),
        }
        if raw_body:
            headers["Content-Type"] = "application/json"
        req = Request(
            self._config.base_url.rstrip("/") + request_target,
            data=raw_body.encode("utf-8") if raw_body else None,
            headers=headers,
            method=verb,
        )
        try:
            with self._opener(req, timeout=self._config.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            code = (
                "AUTH_REJECTED"
                if exc.code in (401, 403)
                else "RATE_LIMITED"
                if exc.code == 429
                else "UPSTREAM_HTTP_ERROR"
            )
            raise NobitexAccountError(code, exc.code) from None
        except (URLError, TimeoutError, OSError):
            raise NobitexAccountError("NETWORK_OR_TIMEOUT") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise NobitexAccountError("MALFORMED_RESPONSE") from None
        if not isinstance(payload, dict):
            raise NobitexAccountError("RESPONSE_NOT_OBJECT")
        if payload.get("status") not in (None, "ok"):
            raise NobitexAccountError("UPSTREAM_API_REJECTED")
        return payload


def _optional_decimal(value: Any, field: str) -> Decimal | None:
    if value is None:
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise NobitexAccountError(f"INVALID_{field.upper()}") from None
    if not result.is_finite() or result < 0:
        raise NobitexAccountError(f"INVALID_{field.upper()}")
    return result


@dataclass(frozen=True, slots=True)
class MarginWallet:
    currency: str
    balance: Decimal | None
    available: Decimal | None
    locked: Decimal | None


@dataclass(frozen=True, slots=True)
class MarginPosition:
    exchange_id: str
    symbol: str
    side: str | None
    quantity: Decimal | None
    liability: Decimal | None
    leverage: Decimal | None
    liquidation_price: Decimal | None


@dataclass(frozen=True, slots=True)
class MarginAccountSnapshot:
    provider: str
    account_scope: str
    instrument_type: str
    request_started_at: datetime
    received_at: datetime
    source_as_of: datetime | None
    consistency: str
    wallets: tuple[MarginWallet, ...]
    positions: tuple[MarginPosition, ...]
    payload_sha256: str


class NobitexMarginAccountAdapter:
    """Read-only Margin account adapter. Unknown source fields remain None."""

    def __init__(self, http: NobitexPrivateHTTP, *, clock: Callable[[], datetime] | None = None):
        self._http = http
        self._clock = clock or (lambda: datetime.now(UTC))

    def fetch_snapshot(self) -> MarginAccountSnapshot:
        observed = self._clock()
        if observed.tzinfo is None or observed.utcoffset() is None:
            raise NobitexAccountError("LOCAL_CLOCK_NOT_TIMEZONE_AWARE")
        wallet_response = self._http.request("POST", "/users/wallets/list", body={"type": "margin"})
        position_response = self._http.request("GET", "/positions/list", query={"status": "active"})
        wallets_raw = wallet_response.get("wallets")
        positions_raw = position_response.get("positions")
        if not isinstance(wallets_raw, (list, dict)) or not isinstance(positions_raw, list):
            raise NobitexAccountError("ACCOUNT_SCHEMA_INVALID")
        wallet_items = list(wallets_raw.values()) if isinstance(wallets_raw, dict) else wallets_raw
        wallets = []
        for item in wallet_items:
            if not isinstance(item, dict):
                raise NobitexAccountError("WALLET_RECORD_INVALID")
            currency = item.get("currency")
            if not isinstance(currency, str) or not currency.strip():
                raise NobitexAccountError("WALLET_CURRENCY_MISSING")
            wallets.append(
                MarginWallet(
                    currency=currency.upper(),
                    balance=_optional_decimal(item.get("balance"), "balance"),
                    available=_optional_decimal(item.get("available"), "available"),
                    locked=_optional_decimal(item.get("locked"), "locked"),
                )
            )
        positions = []
        seen: set[str] = set()
        for item in positions_raw:
            if not isinstance(item, dict):
                raise NobitexAccountError("POSITION_RECORD_INVALID")
            exchange_id = str(item.get("id") or "").strip()
            if not exchange_id or exchange_id in seen:
                raise NobitexAccountError("POSITION_ID_MISSING_OR_DUPLICATE")
            seen.add(exchange_id)
            src, dst = item.get("srcCurrency"), item.get("dstCurrency")
            symbol = f"{src}{dst}".upper() if isinstance(src, str) and isinstance(dst, str) else ""
            side_raw = item.get("side")
            side = (
                {"buy": "LONG", "sell": "SHORT"}.get(str(side_raw).lower())
                if side_raw is not None
                else None
            )
            positions.append(
                MarginPosition(
                    exchange_id=exchange_id,
                    symbol=symbol,
                    side=side,
                    quantity=_optional_decimal(item.get("amount"), "amount"),
                    liability=_optional_decimal(item.get("liability"), "liability"),
                    leverage=_optional_decimal(item.get("leverage"), "leverage"),
                    liquidation_price=_optional_decimal(
                        item.get("liquidationPrice"), "liquidation_price"
                    ),
                )
            )
        received = self._clock()
        if received.tzinfo is None or received.utcoffset() is None or received < observed:
            raise NobitexAccountError("ACCOUNT_CLOCK_INVALID")
        canonical = json.dumps(
            {"wallets": wallet_response, "positions": position_response},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return MarginAccountSnapshot(
            provider="nobitex",
            account_scope="margin",
            instrument_type="MARGIN",
            request_started_at=observed,
            received_at=received,
            source_as_of=None,
            consistency="NON_ATOMIC_READ",
            wallets=tuple(wallets),
            positions=tuple(positions),
            payload_sha256=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        )
