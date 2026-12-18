"""Deterministic FRIDAY operations: task planning, event uncertainty and journal analytics."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from math import isfinite
from typing import Any


class TaskStatus(StrEnum):
    READY = "READY"
    BLOCKED = "BLOCKED"
    RESEARCH_ONLY = "RESEARCH_ONLY"


@dataclass(frozen=True, slots=True)
class ResearchTask:
    task_id: str
    title: str
    status: TaskStatus
    reason: str
    requires: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class WorkflowPlan:
    symbol: str
    timeframe: str
    tasks: tuple[ResearchTask, ...]
    paper_only: bool = True


def build_research_workflow(
    *,
    symbol: str,
    timeframe: str,
    has_market_data: bool,
    has_specialist_consensus: bool = False,
    has_risk_report: bool,
    has_validation: bool,
    kill_switch_tripped: bool,
) -> WorkflowPlan:
    """Create an explicit, deterministic research workflow; never submit orders."""
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("symbol must be a non-empty string")
    if not isinstance(timeframe, str) or not timeframe.strip():
        raise ValueError("timeframe must be a non-empty string")
    tasks = (
        ResearchTask(
            "market_snapshot",
            "Refresh futures market snapshot",
            TaskStatus.READY if has_market_data else TaskStatus.BLOCKED,
            "Confirmed market candles are available."
            if has_market_data
            else "No confirmed market snapshot.",
            ("OHLCV", "instrument identity", "timestamp"),
        ),
        ResearchTask(
            "specialist_consensus",
            "Run 15-specialist consensus",
            TaskStatus.READY if has_specialist_consensus else TaskStatus.BLOCKED,
            "All 15 specialist results are present."
            if has_specialist_consensus
            else "Waiting for a complete 15-specialist result set.",
            ("market_snapshot", "15 specialist results"),
        ),
        ResearchTask(
            "risk_assessment",
            "Validate mark price and exchange risk tiers",
            TaskStatus.READY if has_risk_report else TaskStatus.BLOCKED,
            "Risk report is present."
            if has_risk_report
            else "Fresh mark price and exchange risk tiers are not confirmed.",
            ("mark price", "risk tiers", "position parameters"),
        ),
        ResearchTask(
            "strategy_validation",
            "Review walk-forward strategy validation",
            TaskStatus.READY if has_validation else TaskStatus.RESEARCH_ONLY,
            "Historical validation report is available."
            if has_validation
            else "No current validation report; do not infer strategy edge.",
            ("confirmed candles", "fees", "slippage", "funding"),
        ),
        ResearchTask(
            "paper_gate",
            "Evaluate paper-entry gate",
            TaskStatus.BLOCKED
            if kill_switch_tripped
            or not (has_market_data and has_specialist_consensus and has_risk_report)
            else TaskStatus.READY,
            "Kill switch is tripped."
            if kill_switch_tripped
            else (
                "Market data, full specialist consensus, or risk report missing."
                if not (has_market_data and has_specialist_consensus and has_risk_report)
                else "Research gates can be evaluated; explicit operator action is still required."
            ),
            ("specialist consensus", "fresh risk report", "operator confirmation"),
        ),
        ResearchTask(
            "journal_review",
            "Review paper journal and execution costs",
            TaskStatus.READY,
            "Read-only local paper ledger review.",
            ("closed paper trades", "fees", "net PnL"),
        ),
    )
    return WorkflowPlan(symbol.strip().upper(), timeframe.strip(), tasks)


@dataclass(frozen=True, slots=True)
class MacroEventSnapshot:
    status: str
    events: tuple[dict[str, Any], ...]
    source: str | None
    detail: str


def unavailable_macro_snapshot(
    detail: str = "No economic-calendar provider configured.",
) -> MacroEventSnapshot:
    """Return UNKNOWN explicitly; never synthesize economic events or impact labels."""
    return MacroEventSnapshot("UNKNOWN", (), None, detail)


@dataclass(frozen=True, slots=True)
class TradeMemoryBucket:
    key: str
    closed_trades: int
    win_rate: float
    net_pnl: float
    expectancy: float
    total_fees: float
    profit_factor: float


@dataclass(frozen=True, slots=True)
class TradeMemory:
    total_closed_trades: int
    by_symbol: tuple[TradeMemoryBucket, ...]
    by_timeframe: tuple[TradeMemoryBucket, ...]
    by_direction: tuple[TradeMemoryBucket, ...]
    attribution_scope: str = (
        "Closed paper ledger only; regime, strategy and specialist attribution unavailable "
        "unless explicitly stored with trades."
    )


def build_trade_memory(rows: Iterable[dict[str, Any]]) -> TradeMemory:
    """Aggregate only valid CLOSED trades; missing attribution stays explicitly unknown."""
    groups: dict[str, dict[str, list[dict[str, float]]]] = {
        "symbol": {},
        "timeframe": {},
        "direction": {},
    }
    valid_rows: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("status") != "CLOSED":
            continue
        pnl, fees = row.get("pnl"), row.get("fees", 0.0)
        if (
            isinstance(pnl, bool)
            or not isinstance(pnl, (int, float))
            or not isfinite(float(pnl))
            or isinstance(fees, bool)
            or not isinstance(fees, (int, float))
            or not isfinite(float(fees))
        ):
            continue
        valid_rows.append(row)
        values = {"pnl": float(pnl), "fees": float(fees)}
        for field in groups:
            key = row.get(field)
            if not isinstance(key, str) or not key.strip():
                key = "UNKNOWN"
            groups[field].setdefault(key.strip().upper(), []).append(values)

    def buckets(group: dict[str, list[dict[str, float]]]) -> tuple[TradeMemoryBucket, ...]:
        output = []
        for key, trades in sorted(group.items()):
            pnls = [t["pnl"] for t in trades]
            winners = [p for p in pnls if p > 0]
            losers = [p for p in pnls if p < 0]
            gross_profit, gross_loss = sum(winners), abs(sum(losers))
            output.append(
                TradeMemoryBucket(
                    key=key,
                    closed_trades=len(trades),
                    win_rate=len(winners) / len(trades),
                    net_pnl=sum(pnls),
                    expectancy=sum(pnls) / len(pnls),
                    total_fees=sum(t["fees"] for t in trades),
                    profit_factor=gross_profit / gross_loss
                    if gross_loss
                    else (float("inf") if gross_profit else 0.0),
                )
            )
        return tuple(output)

    return TradeMemory(
        total_closed_trades=len(valid_rows),
        by_symbol=buckets(groups["symbol"]),
        by_timeframe=buckets(groups["timeframe"]),
        by_direction=buckets(groups["direction"]),
    )


@dataclass(frozen=True, slots=True)
class AttributionBucket:
    category: str
    key: str
    closed_trades: int
    win_rate: float
    net_pnl: float
    expectancy: float
    profit_factor: float


def summarize_attribution(rows: Iterable[dict[str, Any]]) -> tuple[AttributionBucket, ...]:
    """Outcome analytics for closed trades with verified entry attribution."""
    group_values: dict[tuple[str, str], list[float]] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("status") != "CLOSED":
            continue
        pnl = row.get("pnl")
        if isinstance(pnl, bool) or not isinstance(pnl, (int, float)) or not isfinite(float(pnl)):
            continue
        snapshot = row.get("attribution")
        if not isinstance(snapshot, dict):
            continue
        group_values.setdefault(
            ("REGIME", str(snapshot.get("market_regime") or "UNKNOWN")), []
        ).append(float(pnl))
        group_values.setdefault(
            ("STRATEGY", str(snapshot.get("strategy_candidate") or "UNKNOWN")), []
        ).append(float(pnl))
        specialists = snapshot.get("specialists")
        if isinstance(specialists, list):
            for specialist in specialists:
                if not isinstance(specialist, dict) or not isinstance(specialist.get("agent"), str):
                    continue
                # Only specialists with an explicit directional vote are attributed.
                if specialist.get("side") not in {"LONG", "SHORT"}:
                    continue
                group_values.setdefault(("SPECIALIST", specialist["agent"]), []).append(float(pnl))
    buckets = []
    for (category, key), pnls in sorted(group_values.items()):
        wins = [value for value in pnls if value > 0]
        losses = [value for value in pnls if value < 0]
        gp, gl = sum(wins), abs(sum(losses))
        buckets.append(
            AttributionBucket(
                category=category,
                key=key,
                closed_trades=len(pnls),
                win_rate=len(wins) / len(pnls),
                net_pnl=sum(pnls),
                expectancy=sum(pnls) / len(pnls),
                profit_factor=gp / gl if gl else (float("inf") if gp else 0.0),
            )
        )
    return tuple(buckets)


@dataclass(frozen=True, slots=True)
class JournalAnalytics:
    closed_trades: int
    win_rate: float
    net_pnl: float
    total_fees: float
    average_win: float
    average_loss: float
    expectancy: float
    profit_factor: float
    max_drawdown_pct: float


def summarize_trade_journal(
    rows: Iterable[dict[str, Any]], *, starting_equity: float = 10_000.0
) -> JournalAnalytics:
    """Calculate chronological closed-trade statistics from realized net PnL."""
    if (
        isinstance(starting_equity, bool)
        or not isinstance(starting_equity, (int, float))
        or not isfinite(float(starting_equity))
        or starting_equity <= 0
    ):
        raise ValueError("starting_equity must be finite and positive")
    closed: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("status") != "CLOSED":
            continue
        pnl, fees = row.get("pnl"), row.get("fees", 0.0)
        if (
            isinstance(pnl, bool)
            or not isinstance(pnl, (int, float))
            or not isfinite(float(pnl))
            or isinstance(fees, bool)
            or not isinstance(fees, (int, float))
            or not isfinite(float(fees))
        ):
            continue
        closed.append({**row, "pnl": float(pnl), "fees": float(fees)})
    closed.sort(key=lambda row: str(row.get("closed_at") or row.get("id") or ""))
    values = [row["pnl"] for row in closed]
    wins = [value for value in values if value > 0]
    losses = [value for value in values if value < 0]
    gross_profit, gross_loss = sum(wins), abs(sum(losses))
    equity = peak = float(starting_equity)
    max_dd = 0.0
    for value in values:
        equity += value
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak * 100 if peak > 0 else 100.0)
    count = len(values)
    return JournalAnalytics(
        closed_trades=count,
        win_rate=len(wins) / count if count else 0.0,
        net_pnl=sum(values),
        total_fees=sum(row["fees"] for row in closed),
        average_win=gross_profit / len(wins) if wins else 0.0,
        average_loss=sum(losses) / len(losses) if losses else 0.0,
        expectancy=sum(values) / count if count else 0.0,
        profit_factor=gross_profit / gross_loss
        if gross_loss
        else (float("inf") if gross_profit else 0.0),
        max_drawdown_pct=max_dd,
    )
