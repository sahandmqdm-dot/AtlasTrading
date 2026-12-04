"""Read-only market-data readiness report for strategy research."""
from __future__ import annotations

from datetime import datetime

from atlas.research.point_in_time_features import build_point_in_time_trend_features


def build_strategy_readiness_report(store, *, now: datetime,
                                    symbols=("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT"),
                                    timeframes=("15m", "1m"), lookback: int = 200) -> dict:
    """Summarize closed-candle feature readiness without authorizing execution."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if isinstance(lookback, bool) or not isinstance(lookback, int) or lookback < 60:
        raise ValueError("lookback must be an integer >= 60")
    candidates = []
    for raw_symbol in symbols:
        symbol = str(raw_symbol).strip().upper()
        for raw_timeframe in timeframes:
            timeframe = str(raw_timeframe).strip().lower()
            manifest = store.manifest(symbol, timeframe)
            if not manifest["count"]:
                candidates.append({"symbol": symbol, "timeframe": timeframe,
                                   "source": None, "status": "NO_DATA", "reason": "no stored candles"})
                continue
            all_rows = store.get_candles(symbol, timeframe)
            for source in manifest["sources"]:
                rows = [row for row in all_rows if row.source.lower() == source.lower()][-lookback:]
                item = {"symbol": symbol, "timeframe": timeframe, "source": source,
                        "stored_candles": len(rows), "status": "BLOCKED"}
                try:
                    features = build_point_in_time_trend_features(
                        rows, as_of=now, expected_source=source
                    )
                    item.update({"status": "READY_RESEARCH_ONLY",
                                 "closed_candles": features["closed_candle_count"],
                                 "data_timestamp": features["data_timestamp"],
                                 "data_age_seconds": round(features["data_age_seconds"], 1),
                                 "max_data_age_seconds": features["max_data_age_seconds"],
                                 "dataset_fingerprint": features["dataset_fingerprint"],
                                 "feature_version": features["feature_version"]})
                except Exception as exc:
                    item["reason"] = f"{type(exc).__name__}: {str(exc)[:180]}"
                candidates.append(item)
    return {
        "status": "available", "mode": "RESEARCH_ONLY", "generated_at": now.isoformat(),
        "candidate_count": len(candidates),
        "ready_count": sum(1 for item in candidates if item["status"] == "READY_RESEARCH_ONLY"),
        "execution_authorized": False, "dispatch_enabled": False,
        "candidates": candidates,
        "note": "Feature/data readiness only; not a profitability test or bot-registration approval.",
    }
