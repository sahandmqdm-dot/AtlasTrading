"""Read-only client for the standalone ChartAnalyzer service."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import ProxyHandler, Request, build_opener


@dataclass(frozen=True, slots=True)
class ServiceResult:
    ok: bool
    status: str
    detail: str
    payload: dict | None = None


class ChartAnalyzerClient:
    """Local-only, GET-only adapter with a dedicated read-only token."""

    def __init__(
        self,
        base_url: str,
        timeout_seconds: float = 3.0,
        readonly_token: str = "",
    ) -> None:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise ValueError("ChartAnalyzer base URL must be a plain local loopback HTTP URL")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be finite and positive")
        if readonly_token and len(readonly_token) < 32:
            raise ValueError("readonly_token must be at least 32 characters")
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = float(timeout_seconds)
        self.readonly_token = readonly_token
        # This adapter is loopback-only. Do not route local API calls through
        # corporate/system HTTP proxies (which can return misleading 401/404s).
        self._opener = build_opener(ProxyHandler({}))

    def _get(self, path: str) -> ServiceResult:
        headers = {
            "Accept": "application/json",
            "User-Agent": "AtlasTrading-ChartAnalyzer-Adapter/0.3",
        }
        if self.readonly_token and path != "/api/v1/health":
            headers["Authorization"] = f"Bearer {self.readonly_token}"
        request = Request(f"{self.base_url}{path}", headers=headers, method="GET")
        try:
            with self._opener.open(request, timeout=self.timeout_seconds) as response:
                raw = response.read(1_000_000)
                payload = json.loads(raw.decode("utf-8")) if raw else {}
                if not isinstance(payload, dict):
                    return ServiceResult(False, "invalid_response", "Expected a JSON object")
                return ServiceResult(True, "online", "Read-only API responded", payload)
        except HTTPError as exc:
            return ServiceResult(False, "http_error", f"HTTP {exc.code}")
        except (URLError, TimeoutError, OSError):
            return ServiceResult(False, "offline", "Service unavailable or timed out")
        except (UnicodeDecodeError, json.JSONDecodeError):
            return ServiceResult(False, "invalid_response", "Service returned invalid JSON")

    def health(self) -> ServiceResult:
        return self._get("/api/v1/health")

    def futures_overview(self, symbol: str = "BTCUSDT") -> ServiceResult:
        if not symbol or not symbol.replace("/", "").isalnum():
            return ServiceResult(False, "invalid_symbol", "Invalid symbol")
        return self._get(f"/api/v1/derivatives/overview?symbol={quote(symbol, safe='')}")
