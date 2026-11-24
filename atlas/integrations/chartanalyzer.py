"""Read-only client for the standalone ChartAnalyzer service."""

from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


@dataclass(frozen=True, slots=True)
class ServiceResult:
    ok: bool
    status: str
    detail: str
    payload: dict | None = None


class ChartAnalyzerClient:
    """Small stdlib-only, GET-only adapter. Never sends trading credentials."""

    def __init__(self, base_url: str, timeout_seconds: float = 3.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def _get(self, path: str) -> ServiceResult:
        request = Request(
            f"{self.base_url}{path}",
            headers={
                "Accept": "application/json",
                "User-Agent": "AtlasTrading-ChartAnalyzer-Adapter/0.1",
            },
            method="GET",
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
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
        return self._get(f"/api/v1/derivatives/overview?symbol={symbol}")
