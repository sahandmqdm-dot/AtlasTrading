"""Read-only market-data adapter for the prediction outcome scheduler.

Providers are injected (or built by the caller); no API credentials or trading
endpoints are required. Only fully closed, validated futures candles are passed
into the journal resolver. Provider failures fail over per market.
"""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from atlas.ai.outcome_scheduler import resolve_pending
from atlas.ai.prediction_journal import PredictionJournal
from atlas.market_data.base import MarketDataProvider

_INTERVAL_MS = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000,
    "30m": 1_800_000, "1h": 3_600_000, "2h": 7_200_000,
    "4h": 14_400_000, "6h": 21_600_000, "12h": 43_200_000,
    "1d": 86_400_000,
}


def _provider_symbol(provider: MarketDataProvider, symbol: str) -> str:
    normalized = symbol.strip().upper().replace("/", "").replace("-", "")
    if provider.name.lower() == "okx":
        if not normalized.endswith("USDT"):
            raise ValueError("only USDT linear swaps can be evaluated")
        return normalized[:-4] + "-USDT-SWAP"
    return normalized


def _normalize_candles(provider: MarketDataProvider, rows: list[Any], *,
                       symbol: str, timeframe: str, now_ms: int) -> list[dict[str, Any]]:
    interval = _INTERVAL_MS.get(timeframe)
    if interval is None:
        raise ValueError(f"unsupported timeframe: {timeframe}")
    if not isinstance(rows, list) or not rows:
        raise ValueError("provider returned no candles")
    expected_symbol = symbol.strip().upper().replace("/", "").replace("-", "")
    parsed: dict[int, dict[str, Any]] = {}
    for candle in rows:
        if candle.symbol.strip().upper().replace("/", "").replace("-", "") != expected_symbol:
            raise ValueError("provider symbol mismatch")
        if candle.timeframe != timeframe or candle.source.strip().lower() != provider.name.strip().lower():
            raise ValueError("provider timeframe/source mismatch")
        stamp = candle.timestamp
        if stamp.tzinfo is None:
            raise ValueError("naive candle timestamp")
        timestamp_ms = int(stamp.astimezone(UTC).timestamp() * 1000)
        if timestamp_ms < 0 or timestamp_ms % interval != 0:
            raise ValueError("candle timestamp is not aligned to timeframe")
        values = (candle.open, candle.high, candle.low, candle.close, candle.volume)
        try:
            numbers = [Decimal(str(value)) for value in values]
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("invalid candle numeric values") from exc
        if any(not value.is_finite() or value < 0 for value in numbers):
            raise ValueError("non-finite or negative candle values")
        open_price, high, low, close, volume = numbers
        if min(open_price, high, low, close) <= 0:
            raise ValueError("non-positive candle price")
        if high < max(open_price, close, low) or low > min(open_price, close, high):
            raise ValueError("inconsistent candle OHLC")
        if timestamp_ms in parsed:
            raise ValueError("duplicate candle timestamp")
        # Exchange adapters differ in whether they include the forming candle.
        # This service independently filters by the candle's scheduled close.
        if timestamp_ms + interval <= now_ms:
            parsed[timestamp_ms] = {"timestamp_ms": timestamp_ms, "close": float(close)}
    return [parsed[key] for key in sorted(parsed)]


def run_provider_outcome_cycle(
    journal: PredictionJournal,
    providers: Iterable[MarketDataProvider],
    *,
    now_ms: int | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    """Fetch and resolve pending markets with per-market public-provider failover."""
    provider_list = tuple(providers)
    if not provider_list:
        raise ValueError("at least one public market-data provider is required")
    names = [p.name.strip().lower() for p in provider_list]
    if len(names) != len(set(names)):
        raise ValueError("provider names must be unique")
    current_ms = int(now_ms if now_ms is not None else datetime.now(UTC).timestamp() * 1000)
    if current_ms < 0:
        raise ValueError("now_ms must be non-negative")
    pending = journal.pending(limit=limit)
    provider_by_name = {p.name.strip().lower(): p for p in provider_list}

    def venue_for(provider_value: str) -> str | None:
        prefix = str(provider_value).strip().lower().split(":", 1)[0]
        return prefix if prefix in {"bitget", "bybit", "okx"} else None

    grouped: dict[tuple[str, str, str], int] = {}
    for item in pending:
        key = (item["symbol"], item["timeframe"], str(item["provider"]))
        grouped[key] = max(grouped.get(key, 0), int(item["horizon_bars"]))

    batches: dict[tuple, list[dict[str, Any]]] = {}
    source_by_market: dict[str, str] = {}
    fetch_errors: list[dict[str, str]] = []
    for (symbol, timeframe, prediction_provider), horizon in grouped.items():
        venue = venue_for(prediction_provider)
        market_label = f"{symbol}/{timeframe}" + (f"@{prediction_provider}" if venue else "")
        if timeframe not in _INTERVAL_MS:
            fetch_errors.append({"market": market_label, "error": "unsupported timeframe"})
            continue
        if horizon > 995:
            fetch_errors.append({"market": market_label, "error": "horizon exceeds provider fetch cap (995 bars)"})
            continue
        required = min(1000, max(100, horizon + 5))
        # Never resolve a venue-specific forecast using another exchange's
        # candles. Legacy non-exchange providers retain the historical fallback.
        candidates = ([provider_by_name[venue]] if venue in provider_by_name else []) if venue else list(provider_list)
        errors = []
        for provider in candidates:
            try:
                if not provider.capabilities().futures_ohlcv:
                    continue
                request_symbol = _provider_symbol(provider, symbol)
                raw = provider.fetch_ohlcv(request_symbol, timeframe, required)
                normalized = _normalize_candles(provider, raw, symbol=symbol,
                                                 timeframe=timeframe, now_ms=current_ms)
                if not normalized:
                    raise ValueError("no fully closed candles returned")
                batch_key = (symbol, timeframe, prediction_provider) if venue else (symbol, timeframe)
                batches[batch_key] = normalized
                source_by_market[market_label] = provider.name
                break
            except Exception as exc:
                errors.append(f"{provider.name}: {type(exc).__name__}: {exc}")
        if market_label not in source_by_market:
            fetch_errors.append({"market": market_label,
                                 "error": " | ".join(errors) or "no matching futures-capable provider"})

    report = resolve_pending(journal, batches, now_ms=current_ms, limit=limit)
    report["provider_by_market"] = source_by_market
    report["fetch_errors"] = fetch_errors
    report["fetch_error_count"] = len(fetch_errors)
    report["scope"] = "read-only public futures OHLCV; no API keys, private endpoints, or order execution"
    return report


def build_public_futures_providers(*, timeout_seconds: float = 6.0) -> list[MarketDataProvider]:
    """Construct the configured public-only crypto futures fallback chain.

    Bitget is primary for the current Android network, followed by OKX and
    Bybit. Constructors perform no network calls; reachability is checked only
    when a pending market actually needs evaluation.
    """
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not 0 < timeout_seconds <= 30:
        raise ValueError("timeout_seconds must be in (0, 30]")
    from atlas.market_data.bitget import BitgetMarketDataProvider
    from atlas.market_data.okx import OKXMarketDataProvider
    from atlas.market_data.bybit import BybitMarketDataProvider

    return [
        BitgetMarketDataProvider(timeout_seconds=float(timeout_seconds)),
        OKXMarketDataProvider(timeout_seconds=float(timeout_seconds)),
        BybitMarketDataProvider(market_type="linear", timeout_seconds=float(timeout_seconds)),
    ]
