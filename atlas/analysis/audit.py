"""Tamper-evident, reproducible audit envelopes for the specialist engine.

Hashes establish integrity of the recorded inputs/outputs; they do not prove that
an exchange supplied truthful data. This module is deliberately order-free.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from atlas.agents.base import AgentResult

ENGINE_VERSION = "atlas-specialist-engine/1.0"


def _canonical(value: Any) -> bytes:
    def normalize(item: Any) -> Any:
        if isinstance(item, Decimal):
            return str(item)
        if isinstance(item, datetime):
            return item.astimezone(UTC).isoformat()
        if isinstance(item, dict):
            return {
                str(k): normalize(v) for k, v in sorted(item.items(), key=lambda pair: str(pair[0]))
            }
        if isinstance(item, (list, tuple)):
            return [normalize(v) for v in item]
        if hasattr(item, "value"):
            return item.value
        if isinstance(item, float):
            if item != item or item in (float("inf"), float("-inf")):
                raise ValueError("Audit payload contains non-finite float")
        if item is None or isinstance(item, (str, int, float, bool)):
            return item
        raise TypeError(f"Unsupported audit value: {type(item).__name__}")

    return json.dumps(
        normalize(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def sha256_payload(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


@dataclass(frozen=True, slots=True)
class AuditRecord:
    run_id: str
    created_at: str
    engine_version: str
    input_sha256: str
    output_sha256: str
    specialist_roster: tuple[str, ...]
    specialist_count: int
    failed_specialists: tuple[str, ...]
    execution_ms: tuple[tuple[str, float], ...]
    execution_mode: str = "READ_ONLY_RESEARCH"


def build_audit_record(
    *,
    candles: Iterable[Any],
    context: dict[str, Any],
    results: tuple[AgentResult, ...],
    consensus: AgentResult,
    final_decision: Any,
    execution_ms: dict[str, float],
    failed_specialists: tuple[str, ...] = (),
) -> AuditRecord:
    candle_rows = [
        {
            "timestamp": row.timestamp,
            "open": row.open,
            "high": row.high,
            "low": row.low,
            "close": row.close,
            "volume": row.volume,
            "symbol": row.symbol,
            "timeframe": row.timeframe,
            "source": row.source,
        }
        for row in candles
    ]
    input_payload = {"candles": candle_rows, "context": context}
    specialist_payload = [
        {
            "agent": r.agent,
            "side": r.side.value,
            "score": r.score,
            "eligible": r.eligible,
            "veto": r.veto,
            "reasons": r.reasons,
        }
        for r in results
    ]
    final_payload = {
        "side": final_decision.side,
        "confidence": final_decision.confidence,
        "status": final_decision.status,
        "evidence_for": final_decision.evidence_for,
        "evidence_against": final_decision.evidence_against,
        "reasoning": final_decision.reasoning,
    }
    output_payload = {
        "specialists": specialist_payload,
        "consensus": {
            "side": consensus.side.value,
            "score": consensus.score,
            "eligible": consensus.eligible,
            "veto": consensus.veto,
            "reasons": consensus.reasons,
        },
        "adjudication": final_payload,
        "execution_ms": execution_ms,
        "failed_specialists": failed_specialists,
    }
    return AuditRecord(
        run_id=str(uuid.uuid4()),
        created_at=datetime.now(UTC).isoformat(),
        engine_version=ENGINE_VERSION,
        input_sha256=sha256_payload(input_payload),
        output_sha256=sha256_payload(output_payload),
        specialist_roster=tuple(r.agent for r in results),
        specialist_count=len(results),
        failed_specialists=failed_specialists,
        execution_ms=tuple((name, round(float(ms), 3)) for name, ms in execution_ms.items()),
    )
