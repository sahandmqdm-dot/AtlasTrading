"""Read-only global crypto sentiment adapter (Alternative.me Fear & Greed)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class SentimentDataError(RuntimeError):
    """Raised when public sentiment data is missing, stale, or invalid."""


@dataclass(frozen=True, slots=True)
class SentimentObservation:
    value: int
    classification: str
    timestamp: datetime
    source: str = "alternative_me_fear_greed"
    scope: str = "global_crypto_market"

    @property
    def normalized_score(self) -> float:
        return (self.value - 50) / 50


class AlternativeMeSentimentProvider:
    """Fetch global Fear & Greed data; this is not a symbol-specific sentiment feed."""

    endpoint = "https://api.alternative.me/fng/"

    def __init__(self, timeout_seconds: float = 6.0) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.timeout_seconds = timeout_seconds

    def fetch_latest(self, *, max_age_seconds: int = 172800) -> SentimentObservation:
        if max_age_seconds <= 0:
            raise ValueError("max_age_seconds must be positive")
        request = Request(self.endpoint, headers={"User-Agent": "AtlasTrading/0.2"})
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
            raise SentimentDataError(f"Global sentiment request failed: {exc}") from exc
        try:
            row = payload["data"][0]
            value = int(row["value"])
            timestamp = datetime.fromtimestamp(int(row["timestamp"]), tz=UTC)
            classification = str(row["value_classification"])
        except (KeyError, IndexError, TypeError, ValueError, OverflowError) as exc:
            raise SentimentDataError(f"Invalid global sentiment response: {exc}") from exc
        if not 0 <= value <= 100 or not classification:
            raise SentimentDataError("Global sentiment value/classification is invalid")
        age = (datetime.now(UTC) - timestamp).total_seconds()
        if age < -300 or age > max_age_seconds:
            raise SentimentDataError("Global sentiment observation is stale or from the future")
        return SentimentObservation(value, classification, timestamp)
