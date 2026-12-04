"""FX reference divergence and lead/lag analysis (read-only).

This module does not infer a trade signal from price spread alone. It requires
timestamped observations, uses bounded history, and rejects stale observations.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from statistics import median
from time import time
from typing import Iterable


@dataclass(frozen=True)
class FXObservation:
    source: str
    market: str
    price_toman: float
    timestamp: float


class FXDivergenceAnalyzer:
    """Small bounded in-memory history for USD/USDT reference and exchanges."""

    def __init__(self, max_points: int = 288, stale_seconds: int = 900):
        if max_points < 2:
            raise ValueError("max_points must be >= 2")
        if stale_seconds < 1:
            raise ValueError("stale_seconds must be positive")
        self.max_points = max_points
        self.stale_seconds = stale_seconds
        self._history: dict[str, deque[FXObservation]] = {}

    @staticmethod
    def _key(source: str, market: str) -> str:
        return f"{source.strip().lower()}::{market.strip().upper()}"

    def add(self, source: str, market: str, price_toman: float,
             timestamp: float | None = None) -> FXObservation:
        source, market = source.strip(), market.strip().upper()
        price = float(price_toman)
        stamp = float(timestamp if timestamp is not None else time())
        if not source or not market:
            raise ValueError("source and market are required")
        if not price > 0 or price != price or price in (float("inf"), float("-inf")):
            raise ValueError("price must be finite and positive")
        if stamp <= 0 or stamp != stamp or stamp in (float("inf"), float("-inf")):
            raise ValueError("timestamp must be finite and positive")
        key = self._key(source, market)
        series = self._history.setdefault(key, deque(maxlen=self.max_points))
        if series and stamp < series[-1].timestamp:
            raise ValueError("out-of-order observation")
        item = FXObservation(source, market, price, stamp)
        series.append(item)
        return item

    def latest(self, source: str, market: str, now: float | None = None) -> dict | None:
        series = self._history.get(self._key(source, market))
        if not series:
            return None
        item = series[-1]
        age = max(0.0, (now if now is not None else time()) - item.timestamp)
        return {"source": item.source, "market": item.market, "price_toman": item.price_toman,
                "timestamp": item.timestamp, "age_seconds": age, "stale": age > self.stale_seconds}

    def series(self, source: str, market: str) -> list[FXObservation]:
        return list(self._history.get(self._key(source, market), ()))

    def compare(self, reference_source: str, reference_market: str,
                 exchange_source: str, exchange_market: str,
                 now: float | None = None) -> dict:
        ref = self.latest(reference_source, reference_market, now)
        exch = self.latest(exchange_source, exchange_market, now)
        base = {"reference": ref, "exchange": exch}
        if not ref or not exch:
            return {**base, "status": "insufficient_data", "premium_pct": None,
                    "delta_toman": None, "direction": "unknown"}
        if ref["stale"] or exch["stale"]:
            return {**base, "status": "stale", "premium_pct": None,
                    "delta_toman": None, "direction": "unknown"}
        delta = exch["price_toman"] - ref["price_toman"]
        premium = delta / ref["price_toman"] * 100
        return {**base, "status": "ok", "delta_toman": delta, "premium_pct": premium,
                "direction": "exchange_above" if delta > 0 else ("exchange_below" if delta < 0 else "aligned")}

    def trend(self, source: str, market: str, lookback_seconds: float,
              now: float | None = None) -> dict:
        current_time = now if now is not None else time()
        points = [x for x in self.series(source, market)
                  if current_time - lookback_seconds <= x.timestamp <= current_time]
        if len(points) < 2:
            return {"status": "insufficient_data", "points": len(points),
                    "change_toman": None, "change_pct": None, "slope_toman_per_hour": None}
        first, last = points[0], points[-1]
        change = last.price_toman - first.price_toman
        pct = change / first.price_toman * 100
        elapsed = max(1.0, last.timestamp - first.timestamp)
        slope = change / elapsed * 3600
        return {"status": "ok", "points": len(points), "start": first.timestamp,
                "end": last.timestamp, "change_toman": change, "change_pct": pct,
                "slope_toman_per_hour": slope}

    def snapshot(self, now: float | None = None) -> dict:
        keys = list(self._history)
        latest = []
        for key in keys:
            src, market = key.split("::", 1)
            latest_item = self.latest(src, market, now)
            if latest_item:
                latest.append(latest_item)
        return {"series_count": len(keys), "observation_count": sum(map(len, self._history.values())),
                "max_points_per_series": self.max_points, "stale_seconds": self.stale_seconds,
                "latest": latest}
