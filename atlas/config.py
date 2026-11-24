"""Application configuration with fail-safe trading defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class Settings:
    app_env: str = os.getenv("APP_ENV", "development")
    app_secret: str = os.getenv("APP_SECRET", "")
    dry_run: bool = _as_bool(os.getenv("DRY_RUN"), True)
    live_trading_enabled: bool = _as_bool(os.getenv("LIVE_TRADING_ENABLED"), False)
    market_data_provider: str = os.getenv("MARKET_DATA_PROVIDER", "mock").lower()
    futures_market_data_provider: str = os.getenv("FUTURES_MARKET_DATA_PROVIDER", "mock").lower()
    max_market_data_age_seconds: int = int(os.getenv("MAX_MARKET_DATA_AGE_SECONDS", "120"))
    chartanalyzer_enabled: bool = _as_bool(os.getenv("CHARTANALYZER_ENABLED"), False)
    chartanalyzer_base_url: str = os.getenv(
        "CHARTANALYZER_BASE_URL", "http://127.0.0.1:8000"
    ).rstrip("/")
    chartanalyzer_timeout_seconds: float = float(
        os.getenv("CHARTANALYZER_TIMEOUT_SECONDS", "3")
    )

    def validate(self) -> None:
        if self.chartanalyzer_timeout_seconds <= 0:
            raise ValueError("CHARTANALYZER_TIMEOUT_SECONDS must be positive")
        if self.max_market_data_age_seconds <= 0:
            raise ValueError("MAX_MARKET_DATA_AGE_SECONDS must be positive")
        if self.live_trading_enabled:
            raise ValueError(
                "LIVE_TRADING_ENABLED=true is prohibited: this application is research/paper-only."
            )
        if not self.dry_run:
            raise ValueError("DRY_RUN=false is prohibited in this release.")


settings = Settings()
settings.validate()
