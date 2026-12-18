"""Three-agent Gemini pilot; all outputs remain advisory and cannot authorize trading."""

from __future__ import annotations

import asyncio
import hashlib
import json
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


def _fingerprint(context: dict[str, Any]) -> str:
    encoded = json.dumps(context, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _validate_evidence(advice: AgentAdvice, allowed_keys: set[str], agent: str) -> None:
    for item in advice.evidence:
        key = item.split(":", 1)[0].strip()
        if key not in allowed_keys:
            raise ValueError(f"{agent}: evidence must reference supplied context keys")


async def run_gemini_pilot(
    router: AIRouter,
    *,
    symbol: str,
    timeframe: str,
    market_context: dict[str, Any],
    deterministic_baseline: dict[str, Any] | None = None,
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
        request = AIRequest(
            agent=agent,
            system_prompt=_BASE_RULES + " Specialist role: " + focus,
            user_prompt=(
                f"Analyze {symbol} on {timeframe}. Return HOLD if required evidence is absent. "
                "List evidence using exact context keys."
            ),
            context={
                "symbol": symbol,
                "timeframe": timeframe,
                "market_context": market_context,
                "data_fingerprint": fingerprint,
            },
            max_tokens=450,
            temperature=0.0,
        )
        async with semaphore:
            response = await router.ask(request)
        advice = parse_agent_advice(response.content)
        _validate_evidence(
            advice, set(market_context) | {"symbol", "timeframe", "data_fingerprint"}, agent
        )
        return PilotReport(
            agent,
            title,
            advice,
            response.provider,
            response.model,
            response.input_tokens,
            response.output_tokens,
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
        try:
            response = await router.ask(
                AIRequest(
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
                )
            )
            advice = parse_agent_advice(response.content)
            _validate_evidence(advice, set(synthesis_context), "technical_analysis")
            commander = PilotReport(
                "technical_analysis",
                "Gemini Commander",
                advice,
                response.provider,
                response.model,
                response.input_tokens,
                response.output_tokens,
            )
        except Exception as exc:
            errors.append(f"commander:{type(exc).__name__}")

    return PilotResult(
        symbol=symbol,
        timeframe=timeframe,
        as_of=datetime.now(UTC).isoformat(),
        data_fingerprint=fingerprint,
        reports=tuple(reports),
        commander=commander,
        status="complete" if commander is not None else "incomplete",
        errors=tuple(errors),
    )
