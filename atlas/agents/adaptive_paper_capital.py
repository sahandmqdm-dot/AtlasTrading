"""Read-only, fail-closed capital recommendations for the paper bot fleet.

This module never edits allocation policies or opens positions. It only emits a
bounded recommendation when immutable costed OOS evidence and ledger checks pass.
"""
from __future__ import annotations

from math import isfinite
import hashlib
import json
from types import SimpleNamespace
from typing import Any, Mapping, Sequence

from atlas.agents.paper_edge_gate import validate_paper_edge


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) else None



def _resolve_edge_report(reports: Mapping[str, Any], strategy_id: Any, version: Any):
    """Resolve evidence by immutable strategy identity, never by bot ID."""
    if not isinstance(strategy_id, str) or not strategy_id.strip() or not isinstance(version, str) or not version.strip():
        return None, None
    key = f"{strategy_id}@{version}"
    report = reports.get(key)
    if report is None:
        nested = reports.get(strategy_id)
        if isinstance(nested, Mapping):
            report = nested.get(version)
    if not isinstance(report, Mapping):
        return None, key
    try:
        canonical = json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    except (TypeError, ValueError):
        return None, key
    fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return dict(report), key, fingerprint


def advise_adaptive_paper_capital(
    bots: Sequence[Mapping[str, Any]],
    edge_reports: Mapping[str, Mapping[str, Any]] | None,
    *,
    ledger_integrity: str = "OK",
    minimum_closed_trades: int = 30,
) -> dict[str, Any]:
    """Return advisory-only per-bot caps; missing evidence always means zero.

    Recommendations are never persisted. Existing configured capital is a hard
    ceiling, and the score is a sizing heuristic rather than a probability.
    """
    if isinstance(minimum_closed_trades, bool) or not isinstance(minimum_closed_trades, int) or minimum_closed_trades < 1:
        raise ValueError("minimum_closed_trades must be a positive integer")
    reports = edge_reports if isinstance(edge_reports, Mapping) else {}
    rows: list[dict[str, Any]] = []
    eligible_total = 0
    for bot in bots:
        if not isinstance(bot, Mapping):
            raise TypeError("each bot must be a mapping")
        bot_id = bot.get("bot_id")
        if not isinstance(bot_id, str) or not bot_id.strip():
            raise ValueError("bot_id is required")
        policy = bot.get("allocation_policy")
        policy = policy if isinstance(policy, Mapping) else {}
        capital = _number(policy.get("capital_quote"))
        performance = bot.get("performance")
        performance = performance if isinstance(performance, Mapping) else {}
        trades = performance.get("trades")
        net_pnl = _number(performance.get("net_pnl"))
        pf = _number(performance.get("profit_factor"))
        drawdown = _number(performance.get("max_drawdown_abs"))
        fees = _number(performance.get("fees"))
        funding = _number(performance.get("funding_paid_net"))
        open_positions = bot.get("open_positions")
        reasons: list[str] = []

        strategy_id = bot.get("strategy_id")
        strategy_version = bot.get("strategy_version")
        if ledger_integrity != "OK":
            reasons.append("LEDGER_INTEGRITY_NOT_OK")
        if capital is None or capital <= 0:
            reasons.append("CAPITAL_POLICY_MISSING_OR_INVALID")
        if not isinstance(trades, int) or isinstance(trades, bool) or trades < minimum_closed_trades:
            reasons.append("INSUFFICIENT_CLOSED_TRADES")
        if net_pnl is None or net_pnl <= 0:
            reasons.append("NET_PNL_NOT_POSITIVE_OR_MISSING")
        if pf is None or pf <= 1.0:
            reasons.append("PROFIT_FACTOR_NOT_ABOVE_ONE")
        if drawdown is None or drawdown < 0:
            reasons.append("DRAWDOWN_MISSING_OR_INVALID")
        if fees is None or fees < 0 or funding is None:
            reasons.append("COST_DATA_INCOMPLETE")
        if not isinstance(open_positions, int) or isinstance(open_positions, bool) or open_positions < 0:
            reasons.append("OPEN_POSITION_COUNT_UNKNOWN")
        elif open_positions > 0:
            mtm = bot.get("mark_to_market")
            if not isinstance(mtm, Mapping) or mtm.get("marks_fresh") is not True:
                reasons.append("OPEN_POSITION_MARKS_NOT_FRESH")
            reasons.append("CAPITAL_CHANGE_FROZEN_WHILE_POSITIONS_OPEN")
        if not isinstance(strategy_id, str) or not strategy_id.strip() or not isinstance(strategy_version, str) or not strategy_version.strip():
            reasons.append("IMMUTABLE_STRATEGY_IDENTITY_MISSING")

        resolved = _resolve_edge_report(reports, strategy_id, strategy_version)
        report = resolved[0] if resolved else None
        evidence_key = resolved[1] if resolved else None
        evidence_fingerprint = resolved[2] if resolved and len(resolved) > 2 else None
        gate = validate_paper_edge(
            SimpleNamespace(strategy_id=strategy_id, strategy_version=strategy_version),
            report,
        )
        reasons.extend(f"EDGE_{reason}" for reason in gate["reasons"])

        candidate_rows = report.get("candidates", []) if isinstance(report, Mapping) else []
        if not isinstance(candidate_rows, list):
            candidate_rows = []
        score = _number(next((c.get("score") for c in candidate_rows
                              if isinstance(c, Mapping) and c.get("strategy_id") == strategy_id
                              and c.get("version") == strategy_version), None))
        if score is None or score <= 0:
            reasons.append("EDGE_SCORE_NOT_POSITIVE_OR_MISSING")
        eligible = not reasons and capital is not None and gate.get("ready") is True and score is not None and score > 0
        if eligible:
            # The score is not a probability. It only scales down the existing cap.
            multiplier = min(1.0, score / 100.0)
            recommended = capital * multiplier
            eligible_total += 1
        else:
            multiplier = 0.0
            recommended = 0.0
        rows.append({
            "bot_id": bot_id,
            "status": "ELIGIBLE_ADVISORY_ONLY" if eligible else "BLOCKED",
            "configured_capital_quote": capital,
            "recommended_capital_quote": round(recommended, 8),
            "recommended_weight_multiplier": round(multiplier, 6),
            "closed_trades": trades if isinstance(trades, int) and not isinstance(trades, bool) else None,
            "strategy_id": strategy_id if isinstance(strategy_id, str) else None,
            "strategy_version": strategy_version if isinstance(strategy_version, str) else None,
            "edge_gate_status": gate.get("status"),
            "evidence_binding_key": evidence_key,
            "evidence_fingerprint_sha256": evidence_fingerprint,
            "reasons": list(dict.fromkeys(reasons)),
        })

    return {
        "status": "ADVISORY_READY" if eligible_total else "BLOCKED_NO_ELIGIBLE_BOTS",
        "eligible_bot_count": eligible_total,
        "bot_count": len(rows),
        "minimum_closed_trades": minimum_closed_trades,
        "ledger_integrity": ledger_integrity,
        "recommendations": rows,
        "policy": "score-scaled cap; never exceeds configured capital; blocked bots receive zero recommendation; no redistribution",
        "advisory_only": True,
        "persisted": False,
        "ledger_mutation": False,
        "dispatch_enabled": False,
        "live_trading_enabled": False,
    }
