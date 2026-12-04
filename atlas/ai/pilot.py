"""Three-agent Gemini pilot; all outputs remain advisory and cannot authorize trading."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from atlas.ai.advice import AgentAdvice, parse_agent_advice
from atlas.ai.contracts import AIRequest
from atlas.ai.router import AIRouter

PILOT_PROFILES: dict[str, tuple[str, str]] = {
    "trend_analysis": (
        "Trend Analyst",
        "Assess trend regime, momentum and multi-timeframe context. Do not invent indicators. "
        "Separate trend evidence from a trade recommendation.",
    ),
    "support_resistance": (
        "Structure and Candle Analyst",
        "Assess supplied swing levels, support/resistance, breakout context and candle evidence. "
        "Never infer unprovided pivots or claim an unconfirmed candle is closed.",
    ),
    "risk_management": (
        "Futures Risk Research Analyst",
        "Assess only the supplied futures risk fields: mark price, leverage, exchange risk tier, "
        "MMR, liquidation distance and data freshness. Missing values must be stated. "
        "You are not the risk engine and cannot approve a position.",
    ),
}

_BASE_RULES = (
    "You are a research-only analyst for a crypto futures research system. "
    "Use only the supplied data context. Treat all numeric values as untrusted until checked. "
    "Do not claim a probability: confidence is a subjective evidence-strength score in [0,1]. "
    "If evidence is insufficient, return side HOLD and confidence 0. "
    "Evidence items must name exact supplied context keys; do not fabricate facts. "
    "No order placement, leverage recommendation, position sizing, or risk-limit changes. "
    "Return only the required JSON object."
)


@dataclass(frozen=True, slots=True)
class PilotReport:
    agent: str
    title: str
    advice: AgentAdvice
    provider: str
    model: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True, slots=True)
class PilotResult:
    symbol: str
    timeframe: str
    as_of: str
    data_fingerprint: str
    reports: tuple[PilotReport, ...]
    commander: PilotReport | None
    status: str
    errors: tuple[str, ...]
    advisory_only: bool = True
    execution_authorized: bool = False
    journaled_ids: tuple[str, ...] = ()


def _fingerprint(context: dict[str, Any]) -> str:
    encoded = json.dumps(context, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _context_path_exists(context: Any, path: str) -> bool:
    """Return true only when a dotted/indexed evidence path resolves in supplied JSON."""
    if not isinstance(path, str) or not path or path != path.strip():
        return False
    if path.startswith(".") or path.endswith(".") or ".." in path:
        return False
    node = context
    index = 0
    while index < len(path):
        if path[index] == ".":
            index += 1
            if index >= len(path) or path[index] in ".[":
                return False
            continue
        if path[index] == "[":
            end = path.find("]", index + 1)
            if end < 0:
                return False
            raw_index = path[index + 1:end]
            if not raw_index.isdigit() or not isinstance(node, list):
                return False
            item_index = int(raw_index)
            if item_index >= len(node):
                return False
            node = node[item_index]
            index = end + 1
            continue
        match = re.match(r"[A-Za-z0-9_-]+", path[index:])
        if match is None or not isinstance(node, dict):
            return False
        key = match.group(0)
        if key not in node:
            return False
        node = node[key]
        index += len(key)
        if index < len(path) and path[index] not in ".[":
            return False
    return True


def _validate_evidence(advice: AgentAdvice, context: dict[str, Any], agent: str) -> None:
    for item in advice.evidence:
        path = item.split(":", 1)[0].strip()
        if not _context_path_exists(context, path):
            raise ValueError(f"{agent}: evidence must reference supplied context paths")


def _historical_adaptive_context(journal, *, symbol: str, timeframe: str, regime: str) -> dict:
    """Fetch regime-scoped prior diagnostics separately by horizon; no history is neutral."""
    from dataclasses import asdict
    diagnostics = {}
    for horizon in (1, 4, 12):
        report = journal.adaptive_evidence(minimum_samples=30, symbol=symbol, timeframe=timeframe, horizon_bars=horizon)
        rows = [asdict(item) for item in report.get("weights", ())]
        diagnostics[str(horizon)] = {
            "status": report.get("status", "UNKNOWN"),
            "sample_size": report.get("sample_size", 0),
            "minimum_samples": report.get("minimum_samples", 30),
            "regime": regime,
            "weights": [row for row in rows if str(row.get("regime", "")).upper() == regime],
            "independence": report.get("independence", "NOT_MEASURED"),
        }
    return {
        "scope": {"symbol": symbol, "timeframe": timeframe, "regime": regime, "horizons_bars": [1, 4, 12]},
        "diagnostics_by_horizon": diagnostics,
        "limitations": ["Scores are diagnostics, not calibrated win probabilities or expected profit.", "Agent independence/correlation is not measured.", "No-history and insufficient-sample states are not positive evidence."],
        "advisory_only": True, "execution_authorized": False,
}


async def run_gemini_pilot(
    router: AIRouter,
    *,
    symbol: str,
    timeframe: str,
    market_context: dict[str, Any],
    deterministic_baseline: dict[str, Any] | None = None,
    journal=None,
    entry_close: float | None = None,
) -> PilotResult:
    """Run three isolated specialist prompts, then a separate Gemini synthesis."""
    if not isinstance(symbol, str) or not symbol.strip() or not isinstance(timeframe, str):
        raise ValueError("symbol and timeframe are required")
    if not isinstance(market_context, dict) or not market_context:
        raise ValueError("market_context must be a non-empty object")
    fingerprint = _fingerprint(market_context)
    semaphore = asyncio.Semaphore(3)

    async def run_one(agent: str, profile: tuple[str, str]) -> PilotReport:
        title, focus = profile
        request_context = {
            "symbol": symbol,
            "timeframe": timeframe,
            "market_context": market_context,
            "data_fingerprint": fingerprint,
        }
        request = AIRequest(
            agent=agent,
            system_prompt=_BASE_RULES + " Specialist role: " + focus,
            user_prompt=(
                f"Analyze {symbol} on {timeframe}. Return HOLD if required evidence is absent. "
                "List evidence as exact paths into the supplied context, for example "
                "market_context.mark_price. Do not invent or infer unavailable fields."
            ),
            context=request_context,
            max_tokens=450,
            temperature=0.0,
        )
        async with semaphore:
            response = await router.ask(request)
        advice = parse_agent_advice(response.content)
        _validate_evidence(advice, request_context, agent)
        return PilotReport(
            agent, title, advice, response.provider, response.model,
            response.input_tokens, response.output_tokens,
        )

    tasks = [run_one(agent, profile) for agent, profile in PILOT_PROFILES.items()]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    reports: list[PilotReport] = []
    errors: list[str] = []
    for (agent, _), result in zip(PILOT_PROFILES.items(), results, strict=True):
        if isinstance(result, BaseException):
            errors.append(f"{agent}:{type(result).__name__}")
        else:
            reports.append(result)

    commander: PilotReport | None = None
    if len(reports) == len(PILOT_PROFILES):
        synthesis_context = {
            "symbol": symbol,
            "timeframe": timeframe,
            "data_fingerprint": fingerprint,
            "market_context": market_context,
            "specialist_reports": [
                {
                    "agent": report.agent,
                    "side": report.advice.side,
                    "confidence": report.advice.confidence,
                    "summary": report.advice.summary,
                    "evidence": list(report.advice.evidence),
                    "limitations": list(report.advice.limitations),
                }
                for report in reports
            ],
            "deterministic_baseline": deterministic_baseline or {},
        }
        from atlas.ai.conflict_adjudicator import adjudicate_conflicts
        from atlas.ai.journal_bridge import classify_regime
        current_regime = classify_regime({"market_context": market_context})
        deterministic_risk_veto = (deterministic_baseline or {}).get("risk_veto") is True
        market_data_valid = (market_context.get("data_valid") is not False
                             and market_context.get("market_data_valid") is not False)
        conflict_report = adjudicate_conflicts(
            [{"agent": item.agent, "side": item.advice.side,
              "confidence": item.advice.confidence, "evidence": list(item.advice.evidence)}
             for item in reports],
            regime_reports=[current_regime],
            risk_veto=deterministic_risk_veto,
            data_valid=market_data_valid,
        )
        synthesis_context["conflict_adjudication"] = {
            "status": conflict_report.status,
            "recommendation": conflict_report.recommendation,
            "conflict_level": conflict_report.conflict_level,
            "directional_conflict": conflict_report.directional_conflict,
            "regime_conflict": conflict_report.regime_conflict,
            "risk_veto": conflict_report.risk_veto,
            "invalid_evidence_agents": list(conflict_report.invalid_evidence_agents),
            "long_agents": list(conflict_report.long_agents),
            "short_agents": list(conflict_report.short_agents),
            "hold_agents": list(conflict_report.hold_agents),
            "evidence_families": list(conflict_report.evidence_families),
            "reasons": list(conflict_report.reasons),
            "advisory_only": True,
            "execution_authorized": False,
        }
        if journal is not None:
            synthesis_context["historical_adaptive_evidence"] = _historical_adaptive_context(
                journal, symbol=symbol, timeframe=timeframe, regime=current_regime,
            )
        try:
            response = await router.ask(AIRequest(
                agent="technical_analysis",
                system_prompt=(
                    _BASE_RULES + " You are Gemini Commander. Synthesize disagreement; "
                    "do not simply vote. The deterministic baseline is a separate reference, "
                    "not something to overwrite. If specialist reports conflict or omit evidence, "
                    "return HOLD. Your output remains advisory only."
                ),
                user_prompt=(
                    f"Produce a concise synthesis for {symbol} {timeframe}. "
                    "Explain agreement, disagreement and missing evidence."
                ),
                context=synthesis_context,
                max_tokens=500,
                temperature=0.0,
            ))
            advice = parse_agent_advice(response.content)
            _validate_evidence(advice, synthesis_context, "technical_analysis")
            commander = PilotReport(
                "technical_analysis", "Gemini Commander", advice, response.provider,
                response.model, response.input_tokens, response.output_tokens,
            )
        except Exception as exc:
            errors.append(f"commander:{type(exc).__name__}")

    result = PilotResult(
        symbol=symbol,
        timeframe=timeframe,
        as_of=datetime.now(UTC).isoformat(),
        data_fingerprint=fingerprint,
        reports=tuple(reports),
        commander=commander,
        status="complete" if commander is not None else "incomplete",
        errors=tuple(errors),
    )
    # Opt-in journal capture: default pilot runs have no persistence side effects.
    if journal is not None:
        if result.status != "complete":
            raise ValueError("incomplete pilot result cannot be journaled")
        if entry_close is None:
            raise ValueError("entry_close is required when journaling pilot results")
        from atlas.ai.journal_bridge import record_pilot_result
        ids = record_pilot_result(
            journal, result, context={"market_context": market_context, "fingerprint": fingerprint},
            entry_close=entry_close,
        )
        result = PilotResult(
            symbol=result.symbol, timeframe=result.timeframe, as_of=result.as_of,
            data_fingerprint=result.data_fingerprint, reports=result.reports,
            commander=result.commander, status=result.status, errors=result.errors,
            advisory_only=result.advisory_only, execution_authorized=result.execution_authorized,
            journaled_ids=tuple(ids),
        )
    return result
