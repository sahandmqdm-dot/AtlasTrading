"""Deterministic, fail-closed futures market-data quality scoring.

Scores are diagnostics, not a substitute for the hard snapshot contract.
Missing evidence is UNKNOWN and never receives an optimistic default.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import UTC, datetime
from math import isfinite


@dataclass(frozen=True, slots=True)
class QualityDimension:
    name: str
    score: float | None
    status: str
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DataQualityReport:
    score: float | None
    status: str
    gate: str
    dimensions: tuple[QualityDimension, ...]
    hard_failures: tuple[str, ...]
    missing_evidence: tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "score": self.score,
            "status": self.status,
            "gate": self.gate,
            "dimensions": [asdict(item) for item in self.dimensions],
            "hard_failures": list(self.hard_failures),
            "missing_evidence": list(self.missing_evidence),
            "score_is_execution_authorization": False,
        }


WEIGHTS = {
    "freshness": 0.25,
    "completeness": 0.25,
    "cross_venue_consistency": 0.15,
    "contract_integrity": 0.20,
    "microstructure": 0.15,
}


def _age_score(age: float, limit: float) -> float:
    if not isfinite(age) or age < -5:
        return 0.0
    return max(0.0, min(100.0, 100.0 * (1.0 - max(0.0, age) / limit)))


def evaluate_futures_data_quality(
    evidence: dict,
    *,
    now: datetime | None = None,
    min_score: float = 80.0,
    max_mark_age_seconds: float = 10.0,
    max_metrics_age_seconds: float = 30.0,
    max_cross_venue_divergence_bps: float = 10.0,
    required_dimensions: tuple[str, ...] = tuple(WEIGHTS),
) -> DataQualityReport:
    """Score one provider/symbol capture. Required fields are intentionally strict.

    Expected evidence keys:
      observed_at, metrics_observed_at, candles, expected_candle_count,
      provider, symbol, contract_id, market_type, quote,
      cross_venue (optional diagnostic dict), orderbook (optional dict).
    """
    unknown_dimensions = set(required_dimensions) - set(WEIGHTS)
    if unknown_dimensions:
        raise ValueError(f"unknown required dimensions: {sorted(unknown_dimensions)}")
    now = now or datetime.now(UTC)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if min_score < 0 or min_score > 100:
        raise ValueError("min_score must be 0..100")
    now = now.astimezone(UTC)
    hard: list[str] = []
    missing: list[str] = []
    dimensions: list[QualityDimension] = []

    def add(name: str, score: float | None, reasons=()):
        dimensions.append(QualityDimension(
            name, round(score, 2) if score is not None else None,
            "UNKNOWN" if score is None else ("PASS" if score >= 80 else "DEGRADED"),
            tuple(reasons),
        ))

    # Freshness: both market marks and derivative metrics need independent timestamps.
    freshness_scores = []
    freshness_fields = [("observed_at", max_mark_age_seconds)]
    if "metrics_observed_at" in evidence:
        freshness_fields.append(("metrics_observed_at", max_metrics_age_seconds))
    for key, limit in freshness_fields:
        value = evidence.get(key)
        if value is None:
            missing.append(key)
            continue
        try:
            ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if ts.tzinfo is None or ts.utcoffset() is None:
                raise ValueError
            age = (now - ts.astimezone(UTC)).total_seconds()
            if age < -5:
                hard.append(f"future_timestamp:{key}")
            if age > limit:
                hard.append(f"stale_feed:{key}")
            freshness_scores.append(_age_score(age, limit))
        except (TypeError, ValueError):
            hard.append(f"invalid_timestamp:{key}")
    freshness_required = 1 + int("metrics_observed_at" in evidence)
    add("freshness", sum(freshness_scores) / len(freshness_scores) if len(freshness_scores) == freshness_required else None,
        ("required freshness timestamps missing",) if len(freshness_scores) != freshness_required else ())

    # Completeness: no synthetic bars; exact count and valid OHLCV rows.
    candles = evidence.get("candles")
    expected = evidence.get("expected_candle_count")
    completeness = None
    if candles is None or expected is None:
        missing.extend(k for k, v in (("candles", candles), ("expected_candle_count", expected)) if v is None)
    else:
        try:
            expected_n = int(expected)
            if expected_n <= 0:
                raise ValueError
            valid = 0
            seen = set()
            for row in candles:
                ts = datetime.fromisoformat(str(row["timestamp"]).replace("Z", "+00:00"))
                if ts.tzinfo is None or ts.utcoffset() is None or ts in seen:
                    raise ValueError
                seen.add(ts)
                o, h, l, c, v = (float(row[k]) for k in ("open", "high", "low", "close", "volume"))
                if not all(isfinite(x) for x in (o, h, l, c, v)) or min(o, h, l, c) <= 0 or v < 0:
                    raise ValueError
                if h < max(o, c, l) or l > min(o, c, h):
                    raise ValueError
                valid += 1
            completeness = 100.0 * min(1.0, valid / expected_n)
            if valid != expected_n:
                hard.append("incomplete_candle_window")
        except (KeyError, TypeError, ValueError, OverflowError):
            hard.append("invalid_or_duplicate_candles")
    add("completeness", completeness)

    # Contract identity is non-negotiable; do not infer missing identity from symbol.
    identity_keys = ("provider", "symbol", "contract_id", "market_type", "quote")
    absent = [key for key in identity_keys if not str(evidence.get(key, "")).strip()]
    if absent:
        missing.extend(absent)
        add("contract_integrity", None, ("contract identity incomplete",))
    else:
        market_type = str(evidence["market_type"]).lower()
        contract_id = str(evidence["contract_id"]).strip()
        contract_failures = []
        if market_type != "linear_perpetual":
            contract_failures.append("unsupported_market_type")
        if "BINANCE" in str(evidence["provider"]).upper():
            contract_failures.append("excluded_provider")
        if not contract_id:
            contract_failures.append("empty_contract_id")
        hard.extend(contract_failures)
        add("contract_integrity", 0.0 if contract_failures else 100.0)

    # Cross venue is optional for OHLCV-only consumers; otherwise UNKNOWN.
    cross = evidence.get("cross_venue")
    if not isinstance(cross, dict):
        if "cross_venue_consistency" in required_dimensions:
            missing.append("cross_venue")
            add("cross_venue_consistency", None, ("independent venue evidence unavailable",))
        else:
            dimensions.append(QualityDimension("cross_venue_consistency", None, "NOT_REQUIRED"))
    else:
        status = cross.get("status")
        divergence = cross.get("divergence_bps")
        if status != "COMPARABLE_DIAGNOSTIC_ONLY" or divergence is None:
            hard.append("cross_venue_comparison_blocked")
            add("cross_venue_consistency", 0.0, ("comparison not valid",))
        else:
            try:
                divergence = float(divergence)
                if not isfinite(divergence) or divergence < 0:
                    raise ValueError
                score = max(0.0, 100.0 * (1.0 - divergence / max_cross_venue_divergence_bps))
                if divergence > max_cross_venue_divergence_bps:
                    hard.append("cross_venue_divergence_exceeded")
                add("cross_venue_consistency", score)
            except (TypeError, ValueError):
                hard.append("invalid_cross_venue_divergence")
                add("cross_venue_consistency", 0.0)

    # Order-book microstructure cannot be assumed from candles.
    book = evidence.get("orderbook")
    if not isinstance(book, dict):
        if "microstructure" in required_dimensions:
            missing.append("orderbook")
            add("microstructure", None, ("order-book evidence unavailable",))
        else:
            dimensions.append(QualityDimension("microstructure", None, "NOT_REQUIRED"))
    else:
        try:
            bid, ask = float(book["best_bid"]), float(book["best_ask"])
            age = float(book["age_seconds"])
            if not all(isfinite(x) for x in (bid, ask, age)) or bid <= 0 or ask <= 0 or age < -5:
                raise ValueError
            if bid >= ask:
                hard.append("crossed_or_locked_orderbook")
                add("microstructure", 0.0)
            elif age > 10:
                hard.append("stale_orderbook")
                add("microstructure", 0.0)
            else:
                spread_bps = (ask - bid) / ((ask + bid) / 2) * 10000
                add("microstructure", max(0.0, 100.0 - spread_bps * 10.0))
        except (KeyError, TypeError, ValueError):
            hard.append("invalid_orderbook")
            add("microstructure", 0.0)

    for name in set(WEIGHTS) - set(required_dimensions):
        if not any(d.name == name for d in dimensions):
            dimensions.append(QualityDimension(name, None, "NOT_REQUIRED"))
    known = [(d.name, d.score) for d in dimensions if d.score is not None and d.name in required_dimensions]
    known_weight = sum(WEIGHTS[name] for name, _ in known)
    score = (sum(WEIGHTS[name] * value for name, value in known) / known_weight
             if known_weight else None)
    if hard:
        gate, status = "BLOCK", "REJECTED"
    elif missing:
        gate, status = "HOLD", "INCOMPLETE_EVIDENCE"
    elif score is not None and score >= min_score:
        gate, status = "ALLOW_RESEARCH", "PASS"
    else:
        gate, status = "BLOCK", "BELOW_THRESHOLD"
    return DataQualityReport(
        round(score, 2) if score is not None else None,
        status, gate, tuple(dimensions), tuple(sorted(set(hard))),
        tuple(sorted(set(missing))),
    )
