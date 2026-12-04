"""Deterministic, read-only scheduler for resolving pending AI forecasts.

The scheduler never fetches data or places orders. A trusted caller supplies
validated OHLCV batches keyed by (symbol, timeframe); PredictionJournal enforces
closed-candle timing, horizon completeness, and idempotent resolution.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from atlas.ai.prediction_journal import PredictionJournal


def resolve_pending(
    journal: PredictionJournal,
    candles_by_market: Mapping[tuple[str, str], list[dict[str, Any]]],
    *,
    now_ms: int | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    """Resolve eligible pending forecasts and return an auditable run summary.

    Missing batches and incomplete horizons remain pending. A market-level data
    gap or malformed batch is isolated and reported; it cannot stop other markets.
    """
    if not isinstance(candles_by_market, Mapping):
        raise ValueError("candles_by_market must be a mapping")
    pending = journal.pending(limit=limit)
    report: dict[str, Any] = {
        "examined": len(pending), "resolved": 0, "waiting_for_data": 0,
        "waiting_for_horizon": 0, "errors": [],
        "scope": "read-only forecast outcome evaluation; no trading or execution authority",
    }
    for prediction in pending:
        market_key = (prediction["symbol"], prediction["timeframe"])
        # Exchange-origin forecasts must be resolved against the same venue.
        # Two-key batches remain supported for legacy/model-origin observations.
        venue_key = (*market_key, prediction["provider"])
        key = venue_key if venue_key in candles_by_market else market_key
        candles = candles_by_market.get(key)
        if not candles:
            report["waiting_for_data"] += 1
            continue
        try:
            result = journal.resolve(prediction["id"], candles=candles, now_ms=now_ms)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            report["errors"].append({
                "prediction_id": prediction["id"], "symbol": key[0],
                "timeframe": key[1], "error": f"{type(exc).__name__}: {exc}",
            })
            continue
        if result["status"] == "RESOLVED":
            report["resolved"] += 1
        else:
            report["waiting_for_horizon"] += 1
    report["error_count"] = len(report["errors"])
    return report
