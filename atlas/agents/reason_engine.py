"""Strategy-aware, deterministic reason normalization for Atlas agents.

Reason codes are derived from evidence strings; they are not free-form AI claims.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True, slots=True)
class Reason:
    code: str
    severity: str
    strategy: str
    message: str


_COMMON = (
    ("DATA", ("data", "missing", "unavailable", "invalid", "stale", "quality"), "DATA_QUALITY"),
    ("RISK", ("risk", "limit", "veto", "exposure", "funding"), "RISK_BLOCK"),
    ("CONFLICT", ("conflict", "mixed", "oppos", "alignment"), "EVIDENCE_CONFLICT"),
    ("QUORUM", ("quorum", "insufficient", "margin", "neutral"), "INSUFFICIENT_CONFIRMATION"),
    ("VOLUME", ("volume", "participation"), "VOLUME_CONFIRMATION"),
    ("STRUCTURE", ("structure", "break", "sweep", "bos", "mss"), "STRUCTURE_CONFIRMATION"),
    ("TREND", ("trend", "ema", "momentum"), "TREND_CONFIRMATION"),
    ("ENTRY", ("entry", "late", "zone", "retest"), "ENTRY_CONDITION"),
    ("VOLATILITY", ("volatility", "atr", "spread"), "VOLATILITY_RISK"),
    ("DERIVATIVES", ("oi", "open interest", "liquidation", "funding"), "DERIVATIVES_CONTEXT"),
)

_STRATEGY_MAP = {
    "NDS": {
        "sweep": "NDS_LIQUIDITY_SWEEP",
        "mss": "NDS_MSS_CONFIRMATION",
        "bos": "NDS_BOS_CONFIRMATION",
        "structure": "NDS_STRUCTURE",
        "entry": "NDS_ENTRY_ZONE",
        "volume": "NDS_VOLUME_CONFIRMATION",
        "retest": "NDS_RETEST",
    },
    "TREND_FOLLOWING": {
        "trend": "TREND_ALIGNMENT",
        "ema": "TREND_EMA_ALIGNMENT",
        "momentum": "TREND_MOMENTUM",
        "pullback": "TREND_PULLBACK",
    },
    "BREAKOUT": {
        "break": "BREAKOUT_LEVEL",
        "volume": "BREAKOUT_VOLUME",
        "retest": "BREAKOUT_RETEST",
        "range": "BREAKOUT_RANGE",
    },
    "MEAN_REVERSION": {
        "rsi": "MR_RSI_EXTREME",
        "extension": "MR_PRICE_EXTENSION",
        "reversion": "MR_CONFIRMATION",
        "trend": "MR_REGIME_FILTER",
    },
}


def classify_reasons(strategy: str, side: str, messages: Iterable[str]) -> tuple[Reason, ...]:
    """Map human-readable evidence to stable reason codes for UI/replay."""
    strategy_key = str(strategy or "GENERIC").upper().replace(" ", "_")
    normalized = [str(msg).strip() for msg in messages if str(msg).strip()]
    result: list[Reason] = []
    for message in normalized:
        low = message.lower()
        code = "GENERAL_EVIDENCE"
        for _, tokens, common_code in _COMMON:
            if any(token in low for token in tokens):
                code = common_code
                break
        specific = _STRATEGY_MAP.get(strategy_key, {})
        for token, mapped in specific.items():
            if token in low:
                code = mapped
                break
        severity = "VETO" if any(x in low for x in ("veto", "blocked", "exceeds", "invalid", "failed", "denied", "limit exceeded", "approval absent")) else "WAIT"
        if side in ("LONG", "SHORT") and severity == "WAIT":
            severity = "SUPPORT"
        result.append(Reason(code, severity, strategy_key, message))
    if not result:
        result.append(Reason("NO_REASON_RECORDED", "WAIT", strategy_key, "No reason text recorded."))
    # Keep order, but de-duplicate identical code/message pairs.
    seen: set[tuple[str, str]] = set()
    unique: list[Reason] = []
    for item in result:
        key = (item.code, item.message)
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return tuple(unique)


def summarize_reasons(strategy: str, side: str, messages: Iterable[str]) -> dict:
    items = classify_reasons(strategy, side, messages)
    return {
        "strategy": strategy or "GENERIC",
        "primary_reason_code": items[0].code,
        "reason_codes": [item.code for item in items],
        "reason_details": [{"code": item.code, "severity": item.severity, "message": item.message} for item in items],
        "decision_state": "VETO" if any(item.severity == "VETO" for item in items) else ("WAIT" if side == "WAIT" else side),
    }
