"""Atlas NiceGUI operations dashboard.

Read-only observability for the central market database. No order/execution path.
Heavy table scans are avoided; snapshots are cached and refreshed asynchronously.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from nicegui import ui

from atlas.analysis.margin_dashboard import DEFAULT_SYMBOLS, load_margin_view
from atlas.analysis.unified_decision import build_unified_decision

ROOT = Path(__file__).resolve().parent


def _configured_path(name: str) -> Path | None:
    value = os.environ.get(name)
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{name} must be an absolute path")
    return path


def _dashboard_storage_secret() -> str:
    value = os.environ.get("ATLAS_DASHBOARD_STORAGE_SECRET", "")
    if len(value) < 32:
        raise RuntimeError("ATLAS_DASHBOARD_STORAGE_SECRET must be at least 32 characters")
    return value


def _env_path(name: str, default: Path) -> Path:
    value = os.environ.get(name)
    return Path(value).expanduser() if value else default


DB = _configured_path("ATLAS_MARKET_DB_PATH")
EDGE_STATE = _env_path(
    "ATLAS_EDGE_STATE_DIR",
    ROOT / "runtime" / "state" / "atlas_failover",
)
CLOCK_DB = _env_path("ATLAS_CLOCK_DB", ROOT / "runtime" / "clock_authority.sqlite3")
COLLECTOR_STATUS = _env_path(
    "ATLAS_COLLECTOR_STATUS",
    ROOT / "runtime" / "nobitex-collector-watchdog-status.json",
)
DECISION_DB = _env_path(
    "ATLAS_DECISION_HISTORY_DB", ROOT / "runtime" / "decision_history.sqlite3"
)
SIGNAL_DB = _env_path(
    "ATLAS_SIGNAL_DB", ROOT / "runtime" / "state" / "signals.sqlite3"
)
APEX_DB = _configured_path("APEX_DECISION_DB_PATH")
CHARTANALYZER_DB = _configured_path("CHARTANALYZER_JOURNAL_DB_PATH")
EXPECTED_AGENTS = (
    "market_regime",
    "trend_analysis",
    "technical_analysis",
    "price_action",
    "market_structure",
    "support_resistance",
    "volume_analysis",
    "order_flow",
    "open_interest",
    "funding_rate",
    "liquidation_analysis",
    "volatility",
    "sentiment",
    "risk_management",
    "portfolio_manager",
)
DECISION_SAMPLE_LIMIT = 300
SIGNAL_SAMPLE_LIMIT = 100
QUALITY_SAMPLE_LIMIT = 5000
ERROR_SAMPLE_LIMIT = 2000
SYMBOLS = DEFAULT_SYMBOLS
RESOLUTIONS = {"1": 60, "5": 300, "15": 900}
WINDOW_SECONDS = 168 * 3600
CACHE_SECONDS = 15
QUALITY_CACHE_SECONDS = 900
_quality_cache: dict[str, Any] = {"at": 0.0, "data": None}
_quality_lock = Lock()
_snapshot_cache: dict[str, Any] = {"at": 0.0, "data": None}
_cache_lock = Lock()


def _connect(path: Path) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=1.5)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only=ON")
    con.execute("PRAGMA busy_timeout=1200")
    return con


def _safe_query(con: sqlite3.Connection, sql: str, params: tuple = (), default=None):
    try:
        row = con.execute(sql, params).fetchone()
        return row[0] if row else default
    except sqlite3.Error:
        return default


def _quality_summary(con: sqlite3.Connection) -> dict[str, Any]:
    """Bounded recent-row sample; never aggregate the full multi-GB fact tables."""
    now = time.monotonic()
    with _quality_lock:
        if (
            _quality_cache["data"] is not None
            and now - _quality_cache["at"] < QUALITY_CACHE_SECONDS
        ):
            return _quality_cache["data"]

    quality_rows = con.execute(
        """
        SELECT id, symbol, assessed_at_ms, healthy, issues_json, risk_authorized
        FROM quality_reports ORDER BY id DESC LIMIT ?
    """,
        (QUALITY_SAMPLE_LIMIT,),
    ).fetchall()
    unhealthy_rows = [row for row in quality_rows if not bool(row["healthy"])]
    issue_counts: Counter[str] = Counter()
    latest_by_symbol: dict[str, sqlite3.Row] = {}
    for row in quality_rows:
        latest_by_symbol.setdefault(str(row["symbol"]), row)
        if not bool(row["healthy"]):
            try:
                issues = json.loads(row["issues_json"] or "{}").get("issues", [])
                if isinstance(issues, list):
                    issue_counts.update(str(issue) for issue in issues if isinstance(issue, str))
            except (ValueError, TypeError, AttributeError):
                issue_counts.update(["QUALITY_ISSUES_JSON_INVALID"])

    error_rows = con.execute(
        """
        SELECT id, feed, error_type, substr(message,1,140) AS message, occurred_at_ms
        FROM collection_errors ORDER BY id DESC LIMIT ?
    """,
        (ERROR_SAMPLE_LIMIT,),
    ).fetchall()
    type_counts = Counter(str(row["error_type"]) for row in error_rows)
    message_counts = Counter(
        (str(row["feed"]), str(row["error_type"]), str(row["message"])) for row in error_rows
    )
    error_types = [
        {"error_type": key, "count": value} for key, value in type_counts.most_common(10)
    ]
    error_messages = [
        {"feed": key[0], "error_type": key[1], "message": key[2], "count": value}
        for key, value in message_counts.most_common(12)
    ]
    errors = {
        "total": len(error_rows),
        "sample_limit": ERROR_SAMPLE_LIMIT,
        "latest_ms": max((int(row["occurred_at_ms"]) for row in error_rows), default=None),
        "types": error_types,
        "messages": error_messages,
    }
    data = {
        "unhealthy": len(unhealthy_rows),
        "quality_rows_sampled": len(quality_rows),
        "quality_sample_limit": QUALITY_SAMPLE_LIMIT,
        "causes": [
            {"issue": key, "occurrences": value} for key, value in issue_counts.most_common(20)
        ],
        "latest": [dict(row) for row in latest_by_symbol.values()],
        "risk_authorized": sum(bool(row["risk_authorized"]) for row in quality_rows),
        "errors": errors,
    }
    with _quality_lock:
        _quality_cache.update(at=time.monotonic(), data=data)
    return data


def _timeframe_freshness_limit(timeframe: str) -> int:
    text = str(timeframe).strip().lower()
    try:
        if text.endswith("m"):
            seconds = int(text[:-1]) * 60
        elif text.endswith("h"):
            seconds = int(text[:-1]) * 3600
        elif text.endswith("d"):
            seconds = int(text[:-1]) * 86400
        else:
            return 900
        return max(300, seconds * 3)
    except (TypeError, ValueError):
        return 900


def _unified_decision_view() -> dict[str, Any]:
    """Read-only fusion of persisted agent adjudications and the separate signal journal.

    It deliberately does not calculate new signals or infer missing brackets. The two
    journals are not joined unless a future schema supplies a shared snapshot identifier.
    """
    records: list[dict[str, Any]] = []
    history_error = None
    if DECISION_DB.is_file():
        try:
            con = _connect(DECISION_DB)
            try:
                # This journal is separate from the 5GB market DB and currently compact.
                # Select the latest id per symbol/timeframe, then fetch only those payloads.
                latest_ids = [
                    int(item[0])
                    for item in con.execute(
                        """
                    SELECT MAX(id) AS latest_id FROM adjudicator_history
                    GROUP BY symbol, timeframe ORDER BY latest_id DESC LIMIT ?
                """,
                        (DECISION_SAMPLE_LIMIT,),
                    ).fetchall()
                ]
                if latest_ids:
                    marks = ",".join("?" for _ in latest_ids)
                    rows = con.execute(
                        f"""
                        SELECT id, symbol, timeframe, timestamp, price, context_json,
                               specialists_json, decision_json, recorded_at
                        FROM adjudicator_history WHERE id IN ({marks}) ORDER BY id DESC
                    """,
                        latest_ids,
                    ).fetchall()
                else:
                    rows = []
            finally:
                con.close()
            seen: set[tuple[str, str]] = set()
            now = datetime.now(UTC)
            for row in rows:
                try:
                    context = json.loads(row["context_json"] or "{}")
                    specialists = json.loads(row["specialists_json"] or "[]")
                    decision = json.loads(row["decision_json"] or "{}")
                    if (
                        not isinstance(context, dict)
                        or not isinstance(specialists, list)
                        or not isinstance(decision, dict)
                    ):
                        raise ValueError("persisted decision payload has invalid shape")
                    symbol, timeframe = str(row["symbol"]), str(row["timeframe"])
                    key = (symbol, timeframe)
                    if key in seen:
                        continue
                    seen.add(key)
                    names = [
                        str(item.get("agent", "")) for item in specialists if isinstance(item, dict)
                    ]
                    roster_valid = (
                        len(specialists) == len(EXPECTED_AGENTS)
                        and len(names) == len(set(names))
                        and set(names) == set(EXPECTED_AGENTS)
                    )
                    agents = []
                    for item in specialists:
                        if not isinstance(item, dict):
                            continue
                        agents.append(
                            {
                                "agent": str(item.get("agent", "UNKNOWN")),
                                "side": str(item.get("side", "UNKNOWN")),
                                "score": item.get("score"),
                                "eligible": bool(item.get("eligible", False)),
                                "veto": bool(item.get("veto", False)),
                                "execution_ms": item.get("execution_ms"),
                                "reasons": "; ".join(
                                    str(x) for x in item.get("reasons", []) if isinstance(x, str)
                                ),
                            }
                        )
                    long_votes = sum(a["side"] == "LONG" and a["eligible"] for a in agents)
                    short_votes = sum(a["side"] == "SHORT" and a["eligible"] for a in agents)
                    hold_votes = sum(a["side"] == "HOLD" for a in agents)
                    stamp = datetime.fromisoformat(str(row["timestamp"]).replace("Z", "+00:00"))
                    if stamp.tzinfo is None:
                        stamp = stamp.replace(tzinfo=UTC)
                    age_seconds = max(0.0, (now - stamp.astimezone(UTC)).total_seconds())
                    fresh = age_seconds <= _timeframe_freshness_limit(timeframe)
                    status = str(decision.get("status", "UNKNOWN"))
                    side = str(decision.get("side", "UNKNOWN"))
                    record = {
                        "id": int(row["id"]),
                        "symbol": symbol,
                        "timeframe": timeframe,
                        "timestamp": stamp.astimezone(UTC).isoformat(),
                        "recorded_at": str(row["recorded_at"]),
                        "price": row["price"],
                        "side": side,
                        "status": status,
                        "confidence": decision.get("confidence", 0),
                        "long_votes": long_votes,
                        "short_votes": short_votes,
                        "hold_votes": hold_votes,
                        "agent_count": len(agents),
                        "roster_valid": roster_valid,
                        "freshness": "FRESH" if fresh else "STALE",
                        "age_minutes": round(age_seconds / 60, 1),
                        "run_id": context.get("audit_run_id", "NOT_RECORDED"),
                        "input_hash": context.get("audit_input_sha256"),
                        "output_hash": context.get("audit_output_sha256"),
                        "snapshot_id": context.get("snapshot_id")
                        or context.get("input_snapshot_id"),
                        "available_at": context.get("available_at"),
                        "expires_at": context.get("expires_at"),
                        "agents": agents,
                        "context": context,
                        "engine_output": None,
                        "engine_output_status": "NOT_PERSISTED",
                    }
                    if not roster_valid:
                        record["status"] = "INCOMPLETE_ROSTER"
                    records.append(record)
                except (ValueError, TypeError, AttributeError, KeyError) as exc:
                    history_error = f"malformed history record: {type(exc).__name__}"
            if records:
                output_con = _connect(DECISION_DB)
                try:
                    table_exists = output_con.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='adjudicator_engine_outputs'"
                    ).fetchone()
                    if table_exists:
                        ids = [row["id"] for row in records]
                        marks = ",".join("?" for _ in ids)
                        output_rows = output_con.execute(
                            f"""
                            SELECT history_id, analysis_run_id, input_sha256, output_sha256,
                                   directional_json, scenarios_json, recorded_at, previous_hash, record_hash
                            FROM adjudicator_engine_outputs WHERE history_id IN ({marks})
                        """,
                            ids,
                        ).fetchall()
                        by_history = {row["id"]: row for row in records}
                        for output in output_rows:
                            history_id = int(output["history_id"])
                            record = {
                                field: output[field]
                                for field in (
                                    "history_id",
                                    "analysis_run_id",
                                    "input_sha256",
                                    "output_sha256",
                                    "directional_json",
                                    "scenarios_json",
                                    "recorded_at",
                                )
                            }
                            prior = output_con.execute(
                                """
                                SELECT record_hash FROM adjudicator_engine_outputs
                                WHERE history_id < ? ORDER BY history_id DESC LIMIT 1
                            """,
                                (history_id,),
                            ).fetchone()
                            expected_previous = prior["record_hash"] if prior else ""
                            payload = json.dumps(
                                {"previous_hash": output["previous_hash"], "record": record},
                                ensure_ascii=False,
                                sort_keys=True,
                                separators=(",", ":"),
                                allow_nan=False,
                            )
                            expected_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
                            linked = by_history.get(history_id)
                            if linked is None:
                                continue
                            context = linked["context"]
                            identity_ok = (
                                output["analysis_run_id"]
                                == f"{context.get('audit_run_id')}:{history_id}"
                                and output["input_sha256"] == context.get("audit_input_sha256")
                                and output["output_sha256"] == context.get("audit_output_sha256")
                            )
                            hash_ok = (
                                output["previous_hash"] == expected_previous
                                and output["record_hash"] == expected_hash
                            )
                            if identity_ok and hash_ok:
                                linked["engine_output"] = {
                                    "directional": json.loads(output["directional_json"]),
                                    "scenarios": json.loads(output["scenarios_json"])
                                    if output["scenarios_json"]
                                    else None,
                                }
                                linked["engine_output_status"] = "HASH_AND_RUN_LINK_VALID"
                            else:
                                linked["engine_output_status"] = "INTEGRITY_OR_RUN_LINK_ERROR"
                except (sqlite3.Error, ValueError, TypeError, KeyError):
                    for record in records:
                        record["engine_output_status"] = "OUTPUT_JOURNAL_READ_OR_PARSE_ERROR"
                finally:
                    output_con.close()
        except (sqlite3.Error, OSError) as exc:
            history_error = f"decision history unavailable: {type(exc).__name__}"

    directional_rows: list[dict[str, Any]] = []
    scenario_rows: list[dict[str, Any]] = []
    for record in records:
        output = record.get("engine_output")
        if not output or record.get("engine_output_status") != "HASH_AND_RUN_LINK_VALID":
            continue
        directional = output.get("directional") or {}
        directional_rows.append(
            {
                "history_id": record["id"],
                "symbol": record["symbol"],
                "timeframe": record["timeframe"],
                "direction": directional.get("direction") or "NO_DIRECTION",
                "confidence": directional.get("confidence"),
                "entry": directional.get("entry_price"),
                "stop": directional.get("stop_loss"),
                "target": directional.get("take_profit"),
                "valid": directional.get("valid"),
            }
        )
        scenarios = output.get("scenarios")
        if isinstance(scenarios, dict):
            for key in ("long", "short"):
                plan = scenarios.get(key)
                if not isinstance(plan, dict):
                    continue
                scenario_rows.append(
                    {
                        "history_id": record["id"],
                        "symbol": record["symbol"],
                        "timeframe": record["timeframe"],
                        "scenario_side": plan.get("side", key.upper()),
                        "status": plan.get("status"),
                        "entry": plan.get("entry"),
                        "stop": plan.get("stop_loss"),
                        "tp1": plan.get("take_profit_1"),
                        "tp2": plan.get("take_profit_2"),
                        "rr": plan.get("reward_risk"),
                        "candidate": scenarios.get("candidate"),
                        "setup_status": scenarios.get("setup_status"),
                    }
                )

    signal_rows: list[dict[str, Any]] = []
    signal_error = None
    if SIGNAL_DB.is_file():
        try:
            con = _connect(SIGNAL_DB)
            try:
                rows = con.execute(
                    """
                    SELECT s.id, s.symbol, s.timeframe, s.side, s.signal_ts, s.entry,
                           s.stop, s.target, s.score, s.provider, s.status,
                           t.target_key, t.target_price
                    FROM signals s LEFT JOIN signal_targets t ON t.signal_id=s.id
                    ORDER BY s.id DESC, t.target_key LIMIT ?
                """,
                    (SIGNAL_SAMPLE_LIMIT * 8,),
                ).fetchall()
            finally:
                con.close()
            by_id: dict[int, dict[str, Any]] = {}
            for row in rows:
                item = by_id.setdefault(
                    int(row["id"]),
                    {
                        "id": int(row["id"]),
                        "symbol": row["symbol"],
                        "timeframe": row["timeframe"],
                        "side": row["side"],
                        "signal_ts": int(row["signal_ts"]),
                        "entry": row["entry"],
                        "stop": row["stop"],
                        "target": row["target"],
                        "score": row["score"],
                        "provider": row["provider"],
                        "status": row["status"],
                        "targets": [],
                    },
                )
                if row["target_key"] is not None:
                    item["targets"].append({"key": row["target_key"], "price": row["target_price"]})
            signal_rows = list(by_id.values())[:SIGNAL_SAMPLE_LIMIT]
        except (sqlite3.Error, OSError) as exc:
            signal_error = f"signal journal unavailable: {type(exc).__name__}"

    latest = records[0] if records else None
    return {
        "records": records,
        "latest": latest,
        "history_sample_limit": DECISION_SAMPLE_LIMIT,
        "history_error": history_error,
        "directional_rows": directional_rows,
        "scenario_rows": scenario_rows,
        "engine_outputs_persisted": sum(
            row.get("engine_output_status") == "HASH_AND_RUN_LINK_VALID" for row in records
        ),
        "signals": signal_rows,
        "signal_sample_limit": SIGNAL_SAMPLE_LIMIT,
        "signal_error": signal_error,
        "linkage_status": "UNLINKED_NO_SHARED_SNAPSHOT_ID",
        "brackets_status": (
            "ENGINE_SCENARIOS_PERSISTED"
            if scenario_rows
            else "DIRECTIONAL_OUTPUT_ONLY"
            if directional_rows
            else "SIGNAL_JOURNAL_ONLY"
            if signal_rows
            else "NO_PERSISTED_ENGINE_OR_SIGNAL_OUTPUTS"
        ),
    }


def _apex_engine_summary() -> dict[str, Any]:
    """Read APEX's independent append-only decision journal without promoting it."""
    if APEX_DB is None:
        return {"state": "NOT_CONFIGURED", "rows": [], "agents": [], "error": None}
    if not APEX_DB.is_file():
        return {"state": "DB_NOT_FOUND", "rows": [], "agents": [], "error": None}
    try:
        con = _connect(APEX_DB)
        try:
            rows = con.execute("""
                SELECT run_id, symbol, action, created_at, payload
                FROM decisions ORDER BY rowid DESC LIMIT 50
            """).fetchall()
        finally:
            con.close()
        result: list[dict[str, Any]] = []
        latest_agents: list[dict[str, Any]] = []
        now = datetime.now(UTC)
        for row in rows:
            payload = json.loads(row["payload"] or "{}")
            if not isinstance(payload, dict):
                continue
            created = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            age_hours = max(0.0, (now - created.astimezone(UTC)).total_seconds() / 3600)
            agents = payload.get("agent_results", [])
            if not isinstance(agents, list):
                agents = []
            sources = sorted(
                {
                    str(evidence.get("source"))
                    for agent in agents
                    if isinstance(agent, dict)
                    for evidence in (agent.get("evidence") or [])
                    if isinstance(evidence, dict) and evidence.get("source")
                }
            )
            agent_rows = []
            for agent in agents:
                if not isinstance(agent, dict):
                    continue
                evidence = agent.get("evidence") or []
                agent_rows.append(
                    {
                        "agent_id": agent.get("agent_id", "UNKNOWN"),
                        "action": agent.get("action", "UNKNOWN"),
                        "confidence": agent.get("confidence"),
                        "family": agent.get("family", "UNKNOWN"),
                        "evidence_count": len(evidence) if isinstance(evidence, list) else 0,
                        "evidence_sources": ", ".join(
                            sorted(
                                {
                                    str(x.get("source"))
                                    for x in evidence
                                    if isinstance(x, dict) and x.get("source")
                                }
                            )
                        ),
                        "abstain_reason": agent.get("abstain_reason"),
                        "rationale": agent.get("rationale", ""),
                    }
                )
            if not latest_agents:
                latest_agents = agent_rows
            risk = payload.get("risk") if isinstance(payload.get("risk"), dict) else {}
            snapshot_id = payload.get("snapshot_id") or payload.get("input_snapshot_id")
            result.append(
                {
                    "run_id": row["run_id"],
                    "symbol": row["symbol"],
                    "action": row["action"],
                    "created_at": str(row["created_at"]),
                    "confidence": payload.get("confidence"),
                    "risk_allowed": bool(risk.get("allowed", False)),
                    "risk_reason": risk.get("reason", "NOT_RECORDED"),
                    "agent_count": len(agent_rows),
                    "evidence_sources": ", ".join(sources) or "NONE",
                    "snapshot_id": snapshot_id,
                    "age_hours": round(age_hours, 1),
                    "freshness": "STALE" if age_hours > 1 else "RECENT",
                    "execution_authorized": False,
                }
            )
        return {
            "state": "AVAILABLE",
            "rows": result,
            "latest": result[0] if result else None,
            "agents": latest_agents,
            "sample_limit": 50,
            "linkage_status": "UNLINKED_NO_SNAPSHOT_ID"
            if result and not result[0]["snapshot_id"]
            else "SNAPSHOT_ID_PRESENT",
            "error": None,
        }
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError) as exc:
        return {"state": "READ_ERROR", "rows": [], "agents": [], "error": type(exc).__name__}


def _chartanalyzer_engine_summary() -> dict[str, Any]:
    """Read ChartAnalyzer's prediction journal; forecast quantiles are not trade targets."""
    if CHARTANALYZER_DB is None:
        return {
            "state": "NOT_CONFIGURED",
            "rows": [],
            "error": None,
        }
    if not CHARTANALYZER_DB.is_file():
        return {
            "state": "DB_NOT_FOUND",
            "rows": [],
            "error": None,
            "futures_scenarios_persisted": 0,
        }
    try:
        con = _connect(CHARTANALYZER_DB)
        try:
            rows = con.execute("""
                SELECT id, key, tf, bar, horizon_h, last, p_up, q10, q50, q90,
                       t_eff, verdict, score, gate, plan, extra, created, status, outcome
                FROM predictions ORDER BY id DESC LIMIT 100
            """).fetchall()
        finally:
            con.close()
        result: list[dict[str, Any]] = []
        futures_scenarios = 0
        for row in rows:
            try:
                plan = json.loads(row["plan"]) if row["plan"] else {}
            except (ValueError, TypeError):
                plan = {"parse_error": True}
            try:
                extra = json.loads(row["extra"]) if row["extra"] else {}
            except (ValueError, TypeError):
                extra = {"parse_error": True}
            if not isinstance(plan, dict):
                plan = {"raw_plan": str(plan)}
            if not isinstance(extra, dict):
                extra = {"raw_extra": str(extra)}
            has_scenarios = isinstance(plan.get("scenarios"), dict) or isinstance(
                extra.get("futures_scenarios"), dict
            )
            futures_scenarios += int(has_scenarios)
            calibration = (
                extra.get("adaptive_calibration")
                if isinstance(extra.get("adaptive_calibration"), dict)
                else {}
            )
            age_hours = max(0.0, (time.time() - float(row["created"] or 0)) / 3600)
            result.append(
                {
                    "id": int(row["id"]),
                    "key": row["key"],
                    "timeframe": row["tf"],
                    "horizon_h": row["horizon_h"],
                    "last": row["last"],
                    "p_up": row["p_up"],
                    "q10": row["q10"],
                    "q50": row["q50"],
                    "q90": row["q90"],
                    "t_eff": row["t_eff"],
                    "verdict": row["verdict"],
                    "score": row["score"],
                    "gate": row["gate"],
                    "plan": plan,
                    "plan_summary": plan.get("action", plan.get("note", "PLAN_NOT_RECORDED")),
                    "market_type": extra.get("market_type", "NOT_RECORDED"),
                    "decision_reason": extra.get("decision_reason_code", "NOT_RECORDED"),
                    "p_up_calibration": calibration.get("status", "NOT_RECORDED"),
                    "p_up_samples": calibration.get("samples"),
                    "status": row["status"],
                    "age_hours": round(age_hours, 1),
                    "snapshot_id": extra.get("snapshot_id"),
                    "has_futures_scenarios": has_scenarios,
                    "has_brackets": any(
                        k in plan
                        for k in ("entry", "entry_price", "stop", "stop_loss", "tp1", "tp2")
                    ),
                }
            )
        return {
            "state": "AVAILABLE",
            "rows": result,
            "latest": result[0] if result else None,
            "sample_limit": 100,
            "futures_scenarios_persisted": futures_scenarios,
            "linkage_status": "UNLINKED_NO_SNAPSHOT_ID"
            if result and not result[0]["snapshot_id"]
            else "SNAPSHOT_ID_PRESENT",
            "error": None,
        }
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError) as exc:
        return {
            "state": "READ_ERROR",
            "rows": [],
            "error": type(exc).__name__,
            "futures_scenarios_persisted": 0,
        }


def _unified_engine_summary(
    decisions: dict[str, Any],
    apex: dict[str, Any],
    chart: dict[str, Any],
) -> dict[str, Any]:
    """Normalize persisted engine evidence without fusing unlinked sources."""
    evidence_rows: list[dict[str, Any]] = []

    for record in decisions.get("records", []):
        status = str(record.get("status", "UNKNOWN")).upper()
        side = str(record.get("side", "UNKNOWN")).upper()
        direction = (
            side
            if status == "DECIDED" and side in {"LONG", "SHORT"}
            else ("WAIT" if status == "INCONCLUSIVE" or side == "HOLD" else "NO_TRADE")
        )
        context = record.get("context", {})
        output = record.get("engine_output") or {}
        directional = output.get("directional") or {}
        scenarios = output.get("scenarios") or {}
        plan_side = "long" if direction == "LONG" else "short" if direction == "SHORT" else None
        plan = scenarios.get(plan_side, {}) if plan_side else {}
        if not isinstance(plan, dict):
            plan = {}
        linked = record.get("engine_output_status") == "HASH_AND_RUN_LINK_VALID"
        levels_allowed = linked and direction in {"LONG", "SHORT"}
        evidence_rows.append(
            {
                "source": "Atlas-15",
                "symbol": record.get("symbol"),
                "timeframe": record.get("timeframe"),
                "market_type": "perpetual"
                if str(record.get("symbol", "")).upper().endswith("-SWAP")
                else "unknown",
                "horizon": context.get("prediction_horizon_hours") or context.get("horizon_hours"),
                "direction": direction,
                "confidence": record.get("confidence"),
                "forecast_p_up": None,
                "entry": plan.get("entry")
                if levels_allowed
                else directional.get("entry_price")
                if levels_allowed
                else None,
                "stop_loss": plan.get("stop_loss")
                if levels_allowed
                else directional.get("stop_loss")
                if levels_allowed
                else None,
                "tp1": plan.get("take_profit_1") if levels_allowed else None,
                "tp2": plan.get("take_profit_2") if levels_allowed else None,
                "freshness": record.get("freshness", "UNKNOWN"),
                "snapshot_id": record.get("snapshot_id"),
                "available_at": record.get("available_at"),
                "expires_at": record.get("expires_at"),
                "lineage_verified": bool(context.get("lineage_verified") is True and linked),
                "detail": f"{status}; engine_output={record.get('engine_output_status')}",
            }
        )

    for record in apex.get("rows", []):
        action = str(record.get("action", "UNKNOWN")).upper()
        direction = (
            action
            if action in {"LONG", "SHORT"}
            else ("WAIT" if action in {"WAIT", "HOLD", "INSUFFICIENT_DATA"} else "NO_TRADE")
        )
        evidence_rows.append(
            {
                "source": "APEX-15",
                "symbol": record.get("symbol"),
                "timeframe": "UNKNOWN",
                "market_type": "unknown",
                "horizon": None,
                "direction": direction,
                "confidence": record.get("confidence"),
                "forecast_p_up": None,
                "entry": None,
                "stop_loss": None,
                "tp1": None,
                "tp2": None,
                "freshness": record.get("freshness", "UNKNOWN"),
                "snapshot_id": record.get("snapshot_id"),
                "available_at": None,
                "expires_at": None,
                "lineage_verified": False,
                "detail": f"risk_allowed={record.get('risk_allowed')}; execution_authorized=False",
            }
        )

    for record in chart.get("rows", []):
        gate = str(record.get("gate", "UNKNOWN")).upper()
        direction = (
            gate
            if gate in {"LONG", "SHORT"}
            else ("NO_TRADE" if gate in {"NO_TRADE", "BLOCKED", "REJECT"} else "WAIT")
        )
        plan = record.get("plan") if isinstance(record.get("plan"), dict) else {}
        market_type = str(record.get("market_type", "unknown")).lower()
        # A plan behind NO_TRADE is retained in the ChartAnalyzer panel, not promoted
        # to a candidate bracket in the unified decision layer.
        plan_allowed = gate in {"LONG", "SHORT", "READY"}
        entry = plan.get("entry") if plan_allowed else None
        if isinstance(entry, list):
            entry = None
        evidence_rows.append(
            {
                "source": "ChartAnalyzer",
                "symbol": str(record.get("key", "")).split(":")[-1],
                "timeframe": record.get("timeframe"),
                "market_type": market_type,
                "horizon": str(record.get("horizon_h"))
                if record.get("horizon_h") is not None
                else None,
                "direction": direction,
                "confidence": None,
                "forecast_p_up": record.get("p_up"),
                "entry": entry,
                "stop_loss": (plan.get("stop") or plan.get("stop_loss")) if plan_allowed else None,
                "tp1": (plan.get("t1") or plan.get("take_profit_1")) if plan_allowed else None,
                "tp2": (plan.get("t2") or plan.get("take_profit_2")) if plan_allowed else None,
                "freshness": "UNKNOWN",
                "snapshot_id": record.get("snapshot_id"),
                "available_at": None,
                "expires_at": None,
                "lineage_verified": False,
                "detail": f"gate={gate}; calibration={record.get('p_up_calibration')}; samples={record.get('p_up_samples')}",
            }
        )

    # Each engine contributes only its newest persisted observation for a given
    # instrument scope. Repeated historical rows must not count as extra votes.
    latest_by_source_scope: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    for row in evidence_rows:
        scope = (
            str(row.get("source") or "").lower(),
            str(row.get("symbol") or "").upper(),
            str(row.get("timeframe") or "").lower(),
            str(row.get("market_type") or "").lower(),
            str(row.get("horizon") or "").lower(),
        )
        latest_by_source_scope.setdefault(scope, row)
    evidence_rows = list(latest_by_source_scope.values())

    grouped: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for row_index, row in enumerate(evidence_rows):
        row["row_id"] = row_index
        key = (
            str(row.get("symbol") or "").upper(),
            str(row.get("timeframe") or "").lower(),
            str(row.get("market_type") or "").lower(),
            str(row.get("horizon") or "").lower(),
        )
        grouped.setdefault(key, []).append(row)

    group_results: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for key, rows in grouped.items():
        group_results[key] = build_unified_decision(rows, primary_source="atlas-15")

    for row in evidence_rows:
        key = (
            str(row.get("symbol") or "").upper(),
            str(row.get("timeframe") or "").lower(),
            str(row.get("market_type") or "").lower(),
            str(row.get("horizon") or "").lower(),
        )
        row["unified_status"] = group_results[key]["status"]

    status_counts = Counter(result["status"] for result in group_results.values())
    ready_groups = sum(
        result["status"] in {"UNIFIED_LONG", "UNIFIED_SHORT"} for result in group_results.values()
    )

    decision_rows: list[dict[str, Any]] = []
    for key, result in group_results.items():
        symbol, timeframe, market_type, horizon = key
        side = result.get("side")
        entry = result.get("entry")
        stop = result.get("stop_loss")
        tp1 = result.get("take_profit_1")
        tp2 = result.get("take_profit_2")
        rr_tp1 = rr_tp2 = None
        if side in {"LONG", "SHORT"} and all(
            isinstance(value, (int, float)) and not isinstance(value, bool)
            for value in (entry, stop, tp1, tp2)
        ):
            risk = entry - stop if side == "LONG" else stop - entry
            reward_1 = tp1 - entry if side == "LONG" else entry - tp1
            reward_2 = tp2 - entry if side == "LONG" else entry - tp2
            if risk > 0 and reward_1 > 0 and reward_2 > 0:
                rr_tp1 = round(reward_1 / risk, 4)
                rr_tp2 = round(reward_2 / risk, 4)
        decision_rows.append(
            {
                "group_id": "|".join(key),
                "symbol": symbol,
                "timeframe": timeframe,
                "market_type": market_type,
                "horizon": horizon or "NOT_RECORDED",
                "status": result.get("status"),
                "reason": result.get("reason"),
                "side": side,
                "source_count": len(result.get("sources", [])),
                "sources": ", ".join(result.get("sources", [])),
                "evidence_count": result.get("evidence_count", 0),
                "snapshot_id": result.get("snapshot_id"),
                "entry": entry,
                "stop_loss": stop,
                "tp1": tp1,
                "tp2": tp2,
                "rr_tp1": rr_tp1,
                "rr_tp2": rr_tp2,
                "bracket_status": result.get("bracket_status"),
                "risk_authorized": False,
                "execution_authorized": False,
            }
        )
    decision_rows.sort(
        key=lambda row: (row["symbol"], row["timeframe"], row["market_type"], row["horizon"])
    )

    return {
        "status": "READY" if ready_groups else "INSUFFICIENT_DATA",
        "reason": "NO_SHARED_VERIFIED_SNAPSHOT"
        if not ready_groups
        else "VERIFIED_CROSS_ENGINE_GROUPS_PRESENT",
        "source_observations": len(evidence_rows),
        "groups": len(group_results),
        "ready_groups": ready_groups,
        "status_counts": dict(status_counts),
        "decision_rows": decision_rows,
        "evidence_rows": evidence_rows,
        "risk_authorized": False,
        "execution_authorized": False,
    }


def _series_snapshot(con: sqlite3.Connection, now_s: int) -> list[dict[str, Any]]:
    result = []
    for symbol in SYMBOLS:
        for resolution, seconds in RESOLUTIONS.items():
            end_s = (now_s // seconds) * seconds
            start_s = end_s - WINDOW_SECONDS
            expected = WINDOW_SECONDS // seconds
            params = ("nobitex", symbol, resolution, start_s, end_s)
            stored = int(
                _safe_query(
                    con,
                    """
                SELECT COUNT(*) FROM candles
                WHERE venue_id=? AND symbol=? AND resolution=?
                  AND timestamp_s>=? AND timestamp_s<?
            """,
                    params,
                    0,
                )
                or 0
            )
            backfill = int(
                _safe_query(
                    con,
                    """
                SELECT COUNT(*) FROM candle_source_lineage
                WHERE venue_id=? AND symbol=? AND resolution=?
                  AND timestamp_s>=? AND timestamp_s<? AND origin='BACKFILL'
            """,
                    params,
                    0,
                )
                or 0
            )
            # Strict, conservative proof: the lineage's first observed time must be
            # at/after the completed bar close. Earlier observations cannot prove
            # when the final bar payload became available.
            pit = int(
                _safe_query(
                    con,
                    """
                SELECT COUNT(*)
                FROM candle_source_lineage l
                JOIN candles c
                  ON c.venue_id=l.venue_id AND c.symbol=l.symbol
                 AND c.resolution=l.resolution AND c.timestamp_s=l.timestamp_s
                WHERE l.venue_id=? AND l.symbol=? AND l.resolution=?
                  AND l.timestamp_s>=? AND l.timestamp_s<?
                  AND l.origin='LIVE_RESPONSE'
                  AND l.first_observed_at_ms >= (l.timestamp_s + ?) * 1000
                  AND c.received_at_ms >= l.first_observed_at_ms
            """,
                    (params[0], params[1], params[2], params[3], params[4], seconds),
                    0,
                )
                or 0
            )
            result.append(
                {
                    "series_key": f"{symbol}-{resolution}",
                    "symbol": symbol,
                    "resolution": f"{int(resolution)}m",
                    "expected": expected,
                    "stored": stored,
                    "backfill": backfill,
                    "pit_proven": pit,
                    "structural_pct": round(stored * 100 / expected, 3) if expected else 0,
                    "pit_pct": round(pit * 100 / expected, 3) if expected else 0,
                    "missing": max(0, expected - stored),
                }
            )
    return result


def _feed_freshness(con: sqlite3.Connection) -> list[dict[str, Any]]:
    feeds = []
    for symbol in SYMBOLS:
        row = con.execute(
            """
            SELECT timestamp_s, received_at_ms FROM candles
            WHERE venue_id='nobitex' AND symbol=? AND resolution='1'
            ORDER BY timestamp_s DESC LIMIT 1
        """,
            (symbol,),
        ).fetchone()
        ts = int(row["received_at_ms"] or 0) if row else 0
        feeds.append(
            {
                "feed": f"Candles · {symbol}",
                "age_s": max(0, int(time.time() * 1000) - ts) / 1000 if ts else None,
            }
        )
        row = con.execute(
            """
            SELECT timestamp_ms, received_at_ms FROM trades
            WHERE venue_id='nobitex' AND symbol=?
            ORDER BY timestamp_ms DESC LIMIT 1
        """,
            (symbol,),
        ).fetchone()
        ts = int(row["received_at_ms"] or 0) if row else 0
        feeds.append(
            {
                "feed": f"Trades · {symbol}",
                "age_s": max(0, int(time.time() * 1000) - ts) / 1000 if ts else None,
            }
        )
        row = con.execute(
            """
            SELECT exchange_ts_ms, received_at_ms FROM orderbook_snapshots
            WHERE venue_id='nobitex' AND symbol=?
            ORDER BY exchange_ts_ms DESC LIMIT 1
        """,
            (symbol,),
        ).fetchone()
        ts = int(row["received_at_ms"] or 0) if row else 0
        feeds.append(
            {
                "feed": f"Orderbook · {symbol}",
                "age_s": max(0, int(time.time() * 1000) - ts) / 1000 if ts else None,
            }
        )
    return feeds


def _edge_status(con: sqlite3.Connection) -> dict[str, Any]:
    row = con.execute("""
        SELECT imported_at_ms, inserted_rows, duplicate_rows, conflict_rows, source_id, source_sha256
        FROM edge_sync_import_batches ORDER BY imported_at_ms DESC LIMIT 1
    """).fetchone()
    batches = int(_safe_query(con, "SELECT COUNT(*) FROM edge_sync_import_batches", default=0) or 0)
    if not row:
        return {
            "batches": batches,
            "last_import_ms": None,
            "inserted": 0,
            "duplicates": 0,
            "conflicts": 0,
            "source_id": None,
        }
    return {
        "batches": batches,
        "last_import_ms": int(row["imported_at_ms"]),
        "inserted": int(row["inserted_rows"] or 0),
        "duplicates": int(row["duplicate_rows"] or 0),
        "conflicts": int(row["conflict_rows"] or 0),
        "source_id": row["source_id"],
        "sha256": row["source_sha256"],
    }


def _clock_ingestion_gate_status() -> dict[str, Any]:
    """Read the exact central ingestion-gate decision; never infer it from a cycle."""
    url = "http://127.0.0.1:8766/api/v1/market-data/clock-authority/ingestion-gate"
    headers = {"Accept": "application/json", "Cache-Control": "no-store"}
    token = (
        os.getenv("ATLAS_CLOCK_AUTHORITY_TOKEN")
        or os.getenv("ATLAS_API_TOKEN")
        or os.getenv("ATLAS_READONLY_TOKEN")
        or ""
    ).strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, headers=headers, method="GET")
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(request, timeout=1.5) as response:
            http_status = int(response.status)
            raw = response.read(256_000)
    except HTTPError as exc:
        http_status = int(exc.code)
        raw = exc.read(256_000)
    except (URLError, TimeoutError, OSError):
        return {
            "status": "UNAVAILABLE",
            "http_status": None,
            "timestamp_ingestion_allowed": False,
            "reasons": ["CLOCK_GATE_API_UNREACHABLE"],
        }
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, TypeError):
        payload = None
    if not isinstance(payload, dict):
        return {
            "status": "INVALID_RESPONSE",
            "http_status": http_status,
            "timestamp_ingestion_allowed": False,
            "reasons": ["CLOCK_GATE_RESPONSE_INVALID"],
        }
    reasons = payload.get("reasons", [])
    if not isinstance(reasons, list):
        reasons = ["CLOCK_GATE_REASONS_INVALID"]
    return {
        "status": str(payload.get("status", "UNKNOWN")),
        "http_status": http_status,
        "timestamp_ingestion_allowed": payload.get("timestamp_ingestion_allowed") is True,
        "last_cycle_recorded_at": payload.get("last_cycle_recorded_at"),
        "cycle_age_seconds": payload.get("cycle_age_seconds"),
        "authority_policy_status": payload.get("authority_policy_status"),
        "reasons": [str(item) for item in reasons],
    }


def _clock_status() -> dict[str, Any]:
    ingestion_gate = _clock_ingestion_gate_status()
    if not CLOCK_DB.is_file():
        return {
            "state": "NOT_CONNECTED",
            "recorded_at": None,
            "source": "clock_authority_events",
            "ingestion_gate": ingestion_gate,
        }
    try:
        con = _connect(CLOCK_DB)
        try:
            row = con.execute("""
                SELECT sequence, event_json FROM clock_authority_events
                WHERE json_extract(event_json, '$.type')='AUTHORITY_CYCLE'
                ORDER BY sequence DESC LIMIT 1
            """).fetchone()
            if not row:
                return {
                    "state": "NO_AUTHORITY_CYCLE",
                    "recorded_at": None,
                    "source": "clock_authority_events",
                    "ingestion_gate": ingestion_gate,
                }
            event = json.loads(row["event_json"])
            policy = event.get("policy", {})
            consensus = policy.get("consensus", {})
            return {
                "state": policy.get("status", "UNKNOWN"),
                "source": "clock_authority_events",
                "recorded_at": event.get("recorded_at"),
                "sequence": int(row["sequence"]),
                "offset_ms": consensus.get("offset_ms"),
                "uncertainty_ms": consensus.get("uncertainty_ms"),
                "independent_groups": consensus.get("independent_groups"),
                "consensus_status": consensus.get("status"),
                "sync_age_seconds": policy.get("windows_sync_age_seconds"),
                "sync_max_age_seconds": policy.get("windows_sync_max_age_seconds"),
                "timestamp_ingestion_allowed": policy.get("timestamp_ingestion_allowed"),
                "pit_certified": policy.get("pit_certified"),
                "execution_authorized": policy.get("execution_authorized"),
                "live_trading_enabled": policy.get("live_trading_enabled"),
                "failures": len(event.get("failures", [])),
                "ingestion_gate": ingestion_gate,
            }
        finally:
            con.close()
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return {
            "state": "READ_ERROR",
            "recorded_at": None,
            "source": "clock_authority_events",
            "ingestion_gate": ingestion_gate,
        }


def _collector_status() -> dict[str, Any]:
    try:
        payload = json.loads(COLLECTOR_STATUS.read_text(encoding="utf-8-sig"))
        return {
            "state": payload.get("state", "UNKNOWN"),
            "updated_at": payload.get("updated_at_utc"),
            "worker_count": payload.get("worker_count", 0),
            "worker_pids": payload.get("worker_pids", []),
            "feed_status": payload.get("feed_status", "UNKNOWN"),
            "reason": payload.get("reason", ""),
            "clock_gate": payload.get("clock_authority_gate", {}),
        }
    except (OSError, ValueError, TypeError):
        return {
            "state": "STATUS_UNAVAILABLE",
            "updated_at": None,
            "worker_count": 0,
            "worker_pids": [],
            "feed_status": "UNKNOWN",
            "reason": "status file missing or invalid",
            "clock_gate": {},
        }


def _load_snapshot_uncached() -> dict[str, Any]:
    if DB is None:
        return {
            "status": "UNAVAILABLE",
            "error": "Canonical market database path is not configured; no legacy database fallback",
        }
    if not DB.is_file():
        return {"status": "UNAVAILABLE", "error": f"Central database not found: {DB}"}
    started = time.perf_counter()
    con = _connect(DB)
    try:
        now_ms = int(time.time() * 1000)
        now_s = now_ms // 1000
        series = _series_snapshot(con, now_s)
        quality = _quality_summary(con)
        edge = _edge_status(con)
        feeds = _feed_freshness(con)
        # No COUNT(*) over the multi-GB fact tables. This is intentionally a bounded
        # operational snapshot, not a full-file integrity scan.
        decisions = _unified_decision_view()
        apex = _apex_engine_summary()
        chart = _chartanalyzer_engine_summary()
        unified_engine = _unified_engine_summary(decisions, apex, chart)
        return {
            "asof_ms": now_ms,
            "query_ms": round((time.perf_counter() - started) * 1000, 1),
            "db_bytes": DB.stat().st_size,
            "series": series,
            "quality": quality,
            "edge": edge,
            "feeds": feeds,
            "clock": _clock_status(),
            "collector": _collector_status(),
            "decisions": decisions,
            "apex": apex,
            "chartanalyzer": chart,
            "risk_authorized": quality["risk_authorized"],
            "unified_engine": unified_engine,
        }
    finally:
        con.close()


def load_snapshot(force: bool = False) -> dict[str, Any]:
    now = time.monotonic()
    with _cache_lock:
        cached = _snapshot_cache["data"]
        if not force and cached is not None and now - _snapshot_cache["at"] < CACHE_SECONDS:
            return cached
        data = _load_snapshot_uncached()
        _snapshot_cache.update(at=time.monotonic(), data=data)
        return data


def _fmt_time(ms: int | None) -> str:
    if not ms:
        return "N/A"
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _age_text(age: float | None) -> str:
    if age is None:
        return "NO DATA"
    if age < 90:
        return f"{age:.1f}s · FRESH"
    if age < 300:
        return f"{age / 60:.1f}m · AGING"
    return f"{age / 60:.1f}m · STALE"


@ui.page("/")
async def dashboard():
    ui.colors(primary="#4b9cff", secondary="#8aa4c8", accent="#59d3c7")
    ui.dark_mode().enable()
    ui.query("body").style("background:#080d17;color:#e8eef8")
    ui.add_head_html("""
    <style>
      .q-page {background:#080d17}
      .atlas-card {background:#101b2b;border:1px solid #26384f;border-radius:14px}
      .atlas-muted {color:#91a5bf}
      .atlas-title {letter-spacing:2px;font-weight:800}
      .q-table th {color:#9fc6f4}
    </style>
    """)
    with ui.column().classes("w-full max-w-[1500px] mx-auto p-4 gap-4"):
        with ui.card().classes("w-full atlas-card"):
            ui.label("ATLAS · MARGIN TRADE INTELLIGENCE").classes("text-2xl atlas-title")
            ui.label("NOBITEX MARGIN · 15M BASE · PAPER ONLY · READ-ONLY · NO ORDER ROUTE").classes(
                "text-xs atlas-muted"
            )
            with ui.row().classes("w-full items-center"):
                margin_symbol = ui.select(
                    options=list(DEFAULT_SYMBOLS), value="BTCIRT", label="Nobitex symbol"
                ).classes("w-48")
                margin_refresh_button = ui.button("Refresh margin", icon="refresh")
                margin_updated = ui.label("Waiting for market evidence…").classes(
                    "text-xs atlas-muted"
                )
            margin_state = ui.label("Margin analysis not loaded").classes("text-lg font-semibold")
            margin_detail = ui.label(
                "Levels remain hidden unless all data and risk gates pass."
            ).classes("text-xs atlas-muted")
            with ui.row().classes("w-full items-start"):
                with ui.card().classes("atlas-card flex-1"):
                    ui.label("Scenario levels · IRR").classes("font-semibold")
                    margin_levels_table = ui.table(
                        columns=[
                            {"name": "level", "label": "Level", "field": "level"},
                            {"name": "value", "label": "Value (IRR)", "field": "value"},
                        ],
                        rows=[],
                        row_key="level",
                    ).classes("w-full")
                with ui.card().classes("atlas-card flex-1"):
                    ui.label("Risk & sizing · paper").classes("font-semibold")
                    margin_risk_table = ui.table(
                        columns=[
                            {"name": "item", "label": "Item", "field": "item"},
                            {"name": "value", "label": "Value", "field": "value"},
                        ],
                        rows=[],
                        row_key="item",
                    ).classes("w-full")
            ui.label("Evidence / gates").classes("font-semibold")
            margin_gate_table = ui.table(
                columns=[
                    {"name": "id", "label": "Gate", "field": "id"},
                    {"name": "name", "label": "Check", "field": "name"},
                    {"name": "status", "label": "Status", "field": "status"},
                    {"name": "reason", "label": "Reason", "field": "reason"},
                ],
                rows=[],
                row_key="id",
            ).classes("w-full")
            margin_evidence_table = ui.table(
                columns=[
                    {"name": "id", "label": "Evidence", "field": "id"},
                    {"name": "tf", "label": "TF", "field": "tf"},
                    {"name": "supports", "label": "Supports", "field": "supports"},
                    {"name": "value", "label": "Observed value", "field": "value"},
                    {"name": "label", "label": "Source type", "field": "label"},
                ],
                rows=[],
                row_key="id",
            ).classes("w-full")
            ui.label(
                "No statistical confidence is inferred. External derivatives data is confirmation-only. Position sizing stays UNAVAILABLE until fee and market evidence are verified."
            ).classes("text-xs atlas-muted")
        with ui.card().classes("w-full atlas-card"):
            ui.label("ATLAS · OPERATIONS").classes("text-xl atlas-title")
            ui.label(
                "CENTRAL MARKET DATA · READ-ONLY OBSERVABILITY · WINDOWS PRIMARY / ANDROID EDGE"
            ).classes("text-xs atlas-muted")
        with ui.row().classes("w-full items-center justify-between"):
            updated = ui.label("Loading snapshot…").classes("text-xs atlas-muted")
            refresh_button = ui.button("Refresh now", icon="refresh")
        with ui.grid(columns=4).classes("w-full"):
            db_size = ui.label("—")
            query_time = ui.label("—")
            pit_mean = ui.label("—")
            risk_count = ui.label("—")
        with ui.card().classes("w-full atlas-card"):
            ui.label("168-hour coverage · 12 series").classes("text-lg font-semibold")
            ui.label(
                "PIT-proven is deliberately strict: LIVE_RESPONSE lineage first observed no earlier than the completed candle close; BACKFILL is excluded."
            ).classes("text-xs atlas-muted")
            series_table = ui.table(
                columns=[
                    {
                        "name": "series_key",
                        "label": "Series",
                        "field": "series_key",
                        "align": "left",
                    },
                    {"name": "resolution", "label": "TF", "field": "resolution"},
                    {"name": "expected", "label": "Expected", "field": "expected"},
                    {"name": "stored", "label": "Stored", "field": "stored"},
                    {"name": "backfill", "label": "Backfill", "field": "backfill"},
                    {"name": "missing", "label": "Missing", "field": "missing"},
                    {"name": "structural_pct", "label": "Structural %", "field": "structural_pct"},
                    {"name": "pit_proven", "label": "PIT proven", "field": "pit_proven"},
                    {"name": "pit_pct", "label": "PIT %", "field": "pit_pct"},
                ],
                rows=[],
                row_key="series_key",
            ).classes("w-full")
        with ui.card().classes("w-full atlas-card"):
            ui.label("Unified Market Intelligence & Decision Center").classes(
                "text-xl font-semibold"
            )
            ui.label(
                "Read-only fusion of persisted 15-agent adjudications and the separate signal journal. No new signals are generated here."
            ).classes("text-xs atlas-muted")
            decision_summary = ui.label("Loading persisted analysis history...").classes("text-sm")
            ui.label("Unified Decision Engine ? fail-closed cross-engine evidence fusion").classes(
                "text-sm font-semibold"
            )
            unified_engine_summary = ui.label(
                "Checking shared snapshots, lineage and freshness..."
            ).classes("text-sm")
            ui.label(
                "Consolidated decision per instrument (only verified cross-engine groups can show a side or price levels)"
            ).classes("text-sm font-semibold")
            unified_decision_table = ui.table(
                columns=[
                    {"name": "symbol", "label": "Symbol", "field": "symbol", "align": "left"},
                    {"name": "timeframe", "label": "TF", "field": "timeframe"},
                    {"name": "market_type", "label": "Market", "field": "market_type"},
                    {"name": "horizon", "label": "Horizon", "field": "horizon"},
                    {"name": "status", "label": "Unified state", "field": "status"},
                    {"name": "side", "label": "Side", "field": "side"},
                    {"name": "source_count", "label": "Engines", "field": "source_count"},
                    {"name": "sources", "label": "Sources", "field": "sources"},
                    {"name": "entry", "label": "Entry", "field": "entry"},
                    {"name": "stop_loss", "label": "Stop", "field": "stop_loss"},
                    {"name": "tp1", "label": "TP1", "field": "tp1"},
                    {"name": "tp2", "label": "TP2", "field": "tp2"},
                    {"name": "rr_tp1", "label": "R:R TP1", "field": "rr_tp1"},
                    {"name": "rr_tp2", "label": "R:R TP2", "field": "rr_tp2"},
                    {
                        "name": "bracket_status",
                        "label": "Bracket evidence",
                        "field": "bracket_status",
                    },
                    {
                        "name": "reason",
                        "label": "Why not ready / decision reason",
                        "field": "reason",
                    },
                ],
                rows=[],
                row_key="group_id",
            ).classes("w-full")
            ui.label(
                "No aggregate confidence is invented. Source-level scores remain in each engine panel; risk and execution authorization are always false here."
            ).classes("text-xs atlas-muted")
            unified_engine_table = ui.table(
                columns=[
                    {"name": "source", "label": "Engine", "field": "source"},
                    {"name": "symbol", "label": "Symbol", "field": "symbol"},
                    {"name": "timeframe", "label": "TF", "field": "timeframe"},
                    {"name": "horizon", "label": "Horizon", "field": "horizon"},
                    {"name": "direction", "label": "Persisted direction", "field": "direction"},
                    {"name": "confidence", "label": "Confidence", "field": "confidence"},
                    {"name": "forecast_p_up", "label": "Raw P(up)", "field": "forecast_p_up"},
                    {"name": "entry", "label": "Entry", "field": "entry"},
                    {"name": "stop_loss", "label": "Stop", "field": "stop_loss"},
                    {"name": "tp1", "label": "TP1", "field": "tp1"},
                    {"name": "tp2", "label": "TP2", "field": "tp2"},
                    {"name": "freshness", "label": "Freshness", "field": "freshness"},
                    {"name": "unified_status", "label": "Fusion state", "field": "unified_status"},
                    {"name": "snapshot_id", "label": "Snapshot ID", "field": "snapshot_id"},
                ],
                rows=[],
                row_key="row_id",
            ).classes("w-full")
            ui.label(
                "Cross-engine consensus requires the same instrument, timeframe, market type, horizon and snapshot_id, verified lineage, available_at and unexpired evidence. No majority vote across unlinked sources."
            ).classes("text-xs atlas-muted")
            decision_table = ui.table(
                columns=[
                    {"name": "symbol", "label": "Symbol", "field": "symbol", "align": "left"},
                    {"name": "timeframe", "label": "TF", "field": "timeframe"},
                    {"name": "side", "label": "Adjudicator", "field": "side"},
                    {"name": "status", "label": "Status", "field": "status"},
                    {"name": "confidence", "label": "Confidence", "field": "confidence"},
                    {"name": "long_votes", "label": "LONG", "field": "long_votes"},
                    {"name": "short_votes", "label": "SHORT", "field": "short_votes"},
                    {"name": "hold_votes", "label": "HOLD", "field": "hold_votes"},
                    {"name": "agent_count", "label": "Agents", "field": "agent_count"},
                    {"name": "freshness", "label": "Freshness", "field": "freshness"},
                    {"name": "age_minutes", "label": "Age min", "field": "age_minutes"},
                ],
                rows=[],
                row_key="id",
            ).classes("w-full")
            agent_selector = ui.select(
                options={}, label="Inspect persisted agent output by symbol / timeframe"
            ).classes("w-full")
            agent_context = ui.label("No persisted agent run selected.").classes(
                "text-xs atlas-muted"
            )
            agent_table = ui.table(
                columns=[
                    {"name": "agent", "label": "Agent", "field": "agent", "align": "left"},
                    {"name": "side", "label": "Vote", "field": "side"},
                    {"name": "score", "label": "Score", "field": "score"},
                    {"name": "eligible", "label": "Eligible", "field": "eligible"},
                    {"name": "veto", "label": "Veto", "field": "veto"},
                    {"name": "execution_ms", "label": "Exec ms", "field": "execution_ms"},
                    {
                        "name": "reasons",
                        "label": "Evidence / reason",
                        "field": "reasons",
                        "align": "left",
                    },
                ],
                rows=[],
                row_key="agent",
            ).classes("w-full")
            ui.label(
                "Persisted market-engine context (inputs / features, not independent engine verdicts)"
            ).classes("text-sm font-semibold")
            context_table = ui.table(
                columns=[
                    {"name": "metric", "label": "Metric", "field": "metric", "align": "left"},
                    {"name": "value", "label": "Persisted value", "field": "value"},
                ],
                rows=[],
                row_key="metric",
            ).classes("w-full")
            ui.label("Persisted directional engine outputs").classes("text-sm font-semibold")
            directional_table = ui.table(
                columns=[
                    {"name": "symbol", "label": "Symbol", "field": "symbol"},
                    {"name": "timeframe", "label": "TF", "field": "timeframe"},
                    {"name": "direction", "label": "Direction", "field": "direction"},
                    {"name": "confidence", "label": "Score", "field": "confidence"},
                    {"name": "entry", "label": "Entry", "field": "entry"},
                    {"name": "stop", "label": "Stop", "field": "stop"},
                    {"name": "target", "label": "Single TP", "field": "target"},
                    {"name": "valid", "label": "Data valid", "field": "valid"},
                ],
                rows=[],
                row_key="history_id",
            ).classes("w-full")
            ui.label("Persisted LONG / SHORT scenario brackets (non-authorizing)").classes(
                "text-sm font-semibold"
            )
            scenario_table = ui.table(
                columns=[
                    {"name": "symbol", "label": "Symbol", "field": "symbol"},
                    {"name": "timeframe", "label": "TF", "field": "timeframe"},
                    {"name": "scenario_side", "label": "Scenario", "field": "scenario_side"},
                    {"name": "status", "label": "Status", "field": "status"},
                    {"name": "entry", "label": "Entry", "field": "entry"},
                    {"name": "stop", "label": "Stop", "field": "stop"},
                    {"name": "tp1", "label": "TP1", "field": "tp1"},
                    {"name": "tp2", "label": "TP2", "field": "tp2"},
                    {"name": "rr", "label": "R:R", "field": "rr"},
                    {"name": "candidate", "label": "Candidate", "field": "candidate"},
                ],
                rows=[],
                row_key="history_id",
            ).classes("w-full")
            signal_status = ui.label("Checking signal journal...").classes("text-sm")
            signal_table = ui.table(
                columns=[
                    {"name": "symbol", "label": "Symbol", "field": "symbol", "align": "left"},
                    {"name": "timeframe", "label": "TF", "field": "timeframe"},
                    {"name": "side", "label": "Side", "field": "side"},
                    {"name": "entry", "label": "Entry", "field": "entry"},
                    {"name": "stop", "label": "Stop", "field": "stop"},
                    {"name": "target", "label": "Legacy TP", "field": "target"},
                    {"name": "targets", "label": "TP records", "field": "targets"},
                    {"name": "status", "label": "Journal status", "field": "status"},
                ],
                rows=[],
                row_key="id",
            ).classes("w-full")
            ui.label(
                "Safety / lineage: no execution route; signal journal is not joined to agent history without a shared snapshot_id. Missing Entry/SL/TP values remain unavailable, never synthesized."
            ).classes("text-xs atlas-muted")

        with ui.card().classes("w-full atlas-card"):
            ui.label("APEX-Quant — Independent 15-Agent Journal").classes("text-xl font-semibold")
            apex_summary = ui.label("Loading APEX journal...").classes("text-sm")
            apex_table = ui.table(
                columns=[
                    {"name": "symbol", "label": "Symbol", "field": "symbol"},
                    {"name": "action", "label": "Decision", "field": "action"},
                    {"name": "confidence", "label": "Confidence", "field": "confidence"},
                    {"name": "risk_allowed", "label": "Paper risk gate", "field": "risk_allowed"},
                    {"name": "risk_reason", "label": "Risk reason", "field": "risk_reason"},
                    {
                        "name": "evidence_sources",
                        "label": "Evidence sources",
                        "field": "evidence_sources",
                    },
                    {"name": "freshness", "label": "Freshness", "field": "freshness"},
                    {"name": "age_hours", "label": "Age h", "field": "age_hours"},
                ],
                rows=[],
                row_key="run_id",
            ).classes("w-full")
            ui.label("APEX specialist outputs for the latest stored run").classes(
                "text-sm font-semibold"
            )
            apex_agent_table = ui.table(
                columns=[
                    {"name": "agent_id", "label": "Agent", "field": "agent_id", "align": "left"},
                    {"name": "action", "label": "Action", "field": "action"},
                    {"name": "confidence", "label": "Confidence", "field": "confidence"},
                    {"name": "family", "label": "Family", "field": "family"},
                    {"name": "evidence_count", "label": "Evidence", "field": "evidence_count"},
                    {"name": "evidence_sources", "label": "Sources", "field": "evidence_sources"},
                    {"name": "abstain_reason", "label": "Abstain", "field": "abstain_reason"},
                    {"name": "rationale", "label": "Rationale", "field": "rationale"},
                ],
                rows=[],
                row_key="agent_id",
            ).classes("w-full")
            ui.label(
                "APEX decision journal is separate from Atlas adjudicator history. Paper-risk verdict is not order permission."
            ).classes("text-xs atlas-muted")

        with ui.card().classes("w-full atlas-card"):
            ui.label("ChartAnalyzer — Forecast & Trade-Gate Journal").classes(
                "text-xl font-semibold"
            )
            chart_summary = ui.label("Loading ChartAnalyzer journal...").classes("text-sm")
            chart_table = ui.table(
                columns=[
                    {"name": "key", "label": "Instrument", "field": "key", "align": "left"},
                    {"name": "timeframe", "label": "TF", "field": "timeframe"},
                    {"name": "horizon_h", "label": "Horizon h", "field": "horizon_h"},
                    {"name": "verdict", "label": "Forecast verdict", "field": "verdict"},
                    {"name": "gate", "label": "Trade gate", "field": "gate"},
                    {"name": "p_up", "label": "P(up) raw", "field": "p_up"},
                    {
                        "name": "p_up_calibration",
                        "label": "Calibration",
                        "field": "p_up_calibration",
                    },
                    {"name": "p_up_samples", "label": "Cal. n", "field": "p_up_samples"},
                    {"name": "market_type", "label": "Market", "field": "market_type"},
                    {"name": "q10", "label": "Q10", "field": "q10"},
                    {"name": "q50", "label": "Q50", "field": "q50"},
                    {"name": "q90", "label": "Q90", "field": "q90"},
                    {"name": "t_eff", "label": "t-eff", "field": "t_eff"},
                    {"name": "plan_summary", "label": "Plan", "field": "plan_summary"},
                    {"name": "status", "label": "Journal", "field": "status"},
                    {"name": "age_hours", "label": "Age h", "field": "age_hours"},
                ],
                rows=[],
                row_key="id",
            ).classes("w-full")
            ui.label(
                "Q10/Q50/Q90 are forecast quantiles, not TP1/TP2. The standalone futures scenario engine is not counted as persisted until its output is recorded."
            ).classes("text-xs atlas-muted")

        with ui.row().classes("w-full items-start"):
            with ui.card().classes("atlas-card flex-1"):
                ui.label("Feed freshness").classes("text-lg font-semibold")
                feed_table = ui.table(
                    columns=[
                        {"name": "feed", "label": "Feed", "field": "feed", "align": "left"},
                        {"name": "age", "label": "Age / state", "field": "age"},
                    ],
                    rows=[],
                ).classes("w-full")
            with ui.card().classes("atlas-card flex-1"):
                ui.label("Historical data-quality debt").classes("text-lg font-semibold")
                unhealthy_label = ui.label("—")
                ui.label(
                    "Issue counts are occurrences; one report can contain multiple causes."
                ).classes("text-xs atlas-muted")
                issue_table = ui.table(
                    columns=[
                        {"name": "issue", "label": "Issue", "field": "issue", "align": "left"},
                        {"name": "occurrences", "label": "Occurrences", "field": "occurrences"},
                    ],
                    rows=[],
                ).classes("w-full")
                ui.label("Latest quality per symbol").classes("text-sm font-semibold")
                latest_quality_table = ui.table(
                    columns=[
                        {"name": "symbol", "label": "Symbol", "field": "symbol"},
                        {"name": "healthy", "label": "Healthy", "field": "healthy"},
                        {"name": "assessed", "label": "Assessed UTC", "field": "assessed"},
                        {"name": "issues", "label": "Current issues", "field": "issues"},
                    ],
                    rows=[],
                ).classes("w-full")
                ui.label("Collector error evidence").classes("text-sm font-semibold")
                error_summary = ui.label("?").classes("text-xs atlas-muted")
                error_table = ui.table(
                    columns=[
                        {"name": "feed", "label": "Feed", "field": "feed", "align": "left"},
                        {"name": "error_type", "label": "Type", "field": "error_type"},
                        {"name": "message", "label": "Message", "field": "message"},
                        {"name": "count", "label": "Count", "field": "count"},
                    ],
                    rows=[],
                ).classes("w-full")
        with ui.row().classes("w-full items-start"):
            with ui.card().classes("atlas-card flex-1"):
                ui.label("Android → Windows transfer").classes("text-lg font-semibold")
                edge_state = ui.label("—")
                edge_details = ui.label("—").classes("text-xs atlas-muted")
                ui.label(
                    "This confirms imported batches only; it is not proof of an always-on transfer heartbeat."
                ).classes("text-xs atlas-muted")
            with ui.card().classes("atlas-card flex-1"):
                ui.label("Collector health").classes("text-lg font-semibold")
                collector_state = ui.label("Checking collector watchdog...").classes("text-sm")
                collector_details = ui.label(
                    "Worker identity, heartbeat and clock-gate state are read from the watchdog status record."
                ).classes("text-xs atlas-muted")
            with ui.card().classes("atlas-card flex-1"):
                ui.label("Clock Authority").classes("text-lg font-semibold")
                clock_state = ui.label("—")
                clock_details = ui.label("—").classes("text-xs atlas-muted")
                ui.label(
                    "Unknown/not connected is shown explicitly; no clock health is inferred from market timestamps."
                ).classes("text-xs atlas-muted")
        with ui.card().classes("w-full atlas-card"):
            ui.label("Safety boundary").classes("text-lg font-semibold")
            ui.label(
                "Execution DISABLED · READ-ONLY · No order route · Risk authorization is not granted by this dashboard"
            ).classes("text-sm")
            ui.label(
                "The dashboard does not modify market records, collector state, risk permissions, or Git state."
            ).classes("text-xs atlas-muted")

        decision_cache_for_ui: dict[int, dict[str, Any]] = {}

        def show_agent_record(record_id):
            try:
                record = (
                    decision_cache_for_ui.get(int(record_id)) if record_id is not None else None
                )
            except (TypeError, ValueError):
                record = None
            if not record:
                agent_context.text = "No persisted agent run selected."
                agent_table.rows = []
                return
            agent_context.text = (
                f"Run #{record['id']} | {record['symbol']} {record['timeframe']} | "
                f"{record['side']} / {record['status']} | price={record['price']} | "
                f"{record['freshness']} ({record['age_minutes']} min) | run_id={record['run_id']} | "
                f"roster={'VALID' if record['roster_valid'] else 'INVALID'}"
            )
            agent_table.rows = record["agents"]
            context_keys = (
                "regime",
                "regime_detail",
                "volatility_regime",
                "trend_strength",
                "ema_fast",
                "ema_slow",
                "ema_mid",
                "ema_long",
                "rsi",
                "macd_line",
                "macd_histogram",
                "atr_pct",
                "momentum_5_pct",
                "momentum_20_pct",
                "bollinger_position",
                "bollinger_width_pct",
                "volume_ratio",
                "order_flow_imbalance",
                "open_interest",
                "funding_rate",
                "liquidation_imbalance",
                "market_structure",
                "risk_ok",
                "consensus_independence_status",
                "consensus_independence_score",
            )
            context_table.rows = [
                {"metric": key, "value": record["context"][key]}
                for key in context_keys
                if key in record["context"]
            ]

        async def update_margin():
            try:
                view = await asyncio.to_thread(load_margin_view, DB, margin_symbol.value)
                scenario = view.get("scenario") or {}
                margin_state.text = (
                    f"{view.get('symbol', margin_symbol.value)} · {view.get('status', 'UNAVAILABLE')} · "
                    f"{view.get('reason', 'NO_REASON_RECORDED')}"
                )
                margin_updated.text = (
                    f"Updated UTC: {datetime.now(UTC).isoformat(timespec='seconds')}"
                )
                margin_detail.text = (
                    f"PIT 15m bars={view.get('bars_15m_pit', 0)} · "
                    f"candle age={view.get('latest_bar_age_s', 'N/A')}s · "
                    f"book age={view.get('book_age_s', 'N/A')}s · "
                    f"catalog age={view.get('catalog', {}).get('age_s', 'N/A')}s · "
                    f"fee={view.get('catalog', {}).get('fee_status', 'UNAVAILABLE')} · "
                    f"risk_authorized={view.get('risk_authorized', False)} · "
                    f"action_permitted={view.get('action_permitted', False)}"
                )
                levels = []
                if scenario.get("direction") in ("LONG", "SHORT"):
                    levels.append({"level": "Entry", "value": scenario.get("entry")})
                    levels.append({"level": "Stop Loss", "value": scenario.get("stop_loss")})
                    levels.extend(
                        {"level": f"TP{i}", "value": value}
                        for i, value in enumerate(scenario.get("take_profits", []), start=1)
                    )
                else:
                    levels.append({"level": "Price levels", "value": "WITHHELD · GATES NOT PASSED"})
                margin_levels_table.rows = levels
                margin_gate_table.rows = scenario.get("gates", [])
                margin_evidence_table.rows = scenario.get("evidence", [])
                margin_risk_table.rows = [
                    {
                        "item": "Paper capital (IRR)",
                        "value": view.get("paper_capital_irr", "UNAVAILABLE"),
                    },
                    {"item": "Risk per trade", "value": f"{view.get('risk_pct', 'UNAVAILABLE')}%"},
                    {
                        "item": "Risk budget (IRR)",
                        "value": view.get("risk_budget_irr", "UNAVAILABLE"),
                    },
                    {"item": "Fee / side", "value": view.get("fee_rate_per_side", "UNAVAILABLE")},
                    {
                        "item": "Position sizing",
                        "value": view.get("position_sizing", "UNAVAILABLE"),
                    },
                    {
                        "item": "Risk authorization",
                        "value": str(view.get("risk_authorized", False)),
                    },
                    {"item": "Order permission", "value": str(view.get("action_permitted", False))},
                ]
            except Exception as exc:
                margin_state.text = f"Margin panel unavailable: {type(exc).__name__}: {exc}"
                margin_levels_table.rows = [{"level": "Price levels", "value": "UNAVAILABLE"}]
                margin_gate_table.rows = []
                margin_evidence_table.rows = []
                margin_risk_table.rows = []

        margin_refresh_button.on_click(lambda: asyncio.create_task(update_margin()))
        margin_symbol.on_value_change(lambda _: asyncio.create_task(update_margin()))
        agent_selector.on_value_change(lambda event: show_agent_record(event.value))

        async def update(force: bool = False):
            try:
                data = await asyncio.to_thread(load_snapshot, force)
                if "error" in data:
                    updated.text = data["error"]
                    return
                updated.text = f"Snapshot: {_fmt_time(data['asof_ms'])} · refresh cache {CACHE_SECONDS}s · query {data['query_ms']} ms"
                db_size.text = f"DB size\n{data['db_bytes'] / 1024**3:.2f} GiB"
                query_time.text = f"Query time\n{data['query_ms']:.1f} ms"
                pit_mean.text = f"Mean strict PIT\n{sum(x['pit_pct'] for x in data['series']) / len(data['series']):.2f}%"
                risk_count.text = f"Risk-authorized reports\n{data['risk_authorized']}"
                series_table.rows = data["series"]
                feed_table.rows = [
                    {"feed": x["feed"], "age": _age_text(x["age_s"])} for x in data["feeds"]
                ]
                unhealthy_label.text = (
                    f"Unhealthy in latest {data['quality']['quality_rows_sampled']:,} quality rows: "
                    f"{data['quality']['unhealthy']:,} (15-minute cache)"
                )
                issue_table.rows = data["quality"]["causes"]
                latest_quality_table.rows = [
                    {
                        "symbol": q["symbol"],
                        "healthy": bool(q["healthy"]),
                        "assessed": _fmt_time(q["assessed_at_ms"]),
                        "issues": ", ".join(json.loads(q["issues_json"]).get("issues", [])) or "?",
                    }
                    for q in data["quality"]["latest"]
                ]
                errors = data["quality"]["errors"]
                error_summary.text = f"Latest {errors['total']:,} error rows sampled (limit {errors['sample_limit']}); latest: {_fmt_time(errors['latest_ms'])}; types: {errors['types']}"
                error_table.rows = errors["messages"]
                unified = data["unified_engine"]
                unified_engine_summary.text = (
                    f"Engine state: {unified['status']} | observations={unified['source_observations']} | "
                    f"instrument/timeframe/horizon groups={unified['groups']} | "
                    f"cross-engine decisions={unified['ready_groups']} | states={unified['status_counts']} | "
                    f"risk_authorized=False | execution_authorized=False | reason={unified['reason']}"
                )
                unified_decision_table.rows = unified["decision_rows"]
                unified_engine_table.rows = unified["evidence_rows"]
                decisions = data["decisions"]
                decision_table.rows = [
                    {
                        k: row[k]
                        for k in (
                            "id",
                            "symbol",
                            "timeframe",
                            "side",
                            "status",
                            "confidence",
                            "long_votes",
                            "short_votes",
                            "hold_votes",
                            "agent_count",
                            "freshness",
                            "age_minutes",
                        )
                    }
                    for row in decisions["records"]
                ]
                decision_cache_for_ui.clear()
                decision_cache_for_ui.update({row["id"]: row for row in decisions["records"]})
                decision_summary.text = (
                    f"Persisted analysis: {len(decisions['records'])} latest symbol/timeframe pairs "
                    f"across {len({row['symbol'] for row in decisions['records']})} symbols "
                    f"(maximum {decisions['history_sample_limit']} pairs). "
                    f"Latest: {decisions['latest']['symbol']} {decisions['latest']['timeframe']} "
                    f"{decisions['latest']['side']} ({decisions['latest']['status']}) "
                    f"{decisions['latest']['freshness']}"
                    if decisions["latest"]
                    else f"No persisted adjudicator history found. {decisions['history_error'] or ''}"
                )
                selector_options = {
                    str(
                        row["id"]
                    ): f"{row['symbol']} · {row['timeframe']} · {row['side']} · #{row['id']}"
                    for row in decisions["records"]
                }
                agent_selector.options = selector_options
                if selector_options:
                    current = (
                        str(agent_selector.value) if agent_selector.value is not None else None
                    )
                    selected = (
                        current if current in selector_options else next(iter(selector_options))
                    )
                    agent_selector.value = selected
                    show_agent_record(selected)
                else:
                    agent_selector.value = None
                    show_agent_record(None)
                directional_table.rows = decisions["directional_rows"]
                scenario_table.rows = decisions["scenario_rows"]
                if decisions["engine_outputs_persisted"]:
                    decision_summary.text += (
                        f" | linked engine-output records: {decisions['engine_outputs_persisted']} "
                        f"(run identity + hash check passed)"
                    )
                else:
                    signal_status.text = (
                        "Engine signal/scenario outputs have not yet been persisted for these historical runs. "
                        "New analysis runs will append the actual directional and LONG/SHORT scenario outputs."
                    )
                if decisions["signals"]:
                    signal_status.text += (
                        " | Signal journal is separate and has no shared snapshot_id."
                    )
                    signal_status.text += (
                        f"Persisted signal journal records in bounded sample: {len(decisions['signals'])}. "
                        f"Linkage to agent history: {decisions['linkage_status']} (no shared snapshot_id)."
                    )
                    signal_table.rows = [
                        {
                            **{
                                k: row[k]
                                for k in (
                                    "id",
                                    "symbol",
                                    "timeframe",
                                    "side",
                                    "entry",
                                    "stop",
                                    "target",
                                    "status",
                                )
                            },
                            "targets": ", ".join(f"{t['key']}={t['price']}" for t in row["targets"])
                            or "No target rows",
                        }
                        for row in decisions["signals"]
                    ]
                else:
                    if not decisions["engine_outputs_persisted"]:
                        signal_status.text += " No signal-journal records exist either; no bracket values are invented."
                    else:
                        signal_status.text += " Signal journal has no records; engine scenarios above are research-only."
                    signal_table.rows = []
                apex = data["apex"]
                apex_summary.text = f"APEX journal: {len(apex['rows'])} latest rows sampled. " + (
                    f"Latest {apex['latest']['symbol']} {apex['latest']['action']} | "
                    f"{apex['latest']['freshness']} ({apex['latest']['age_hours']}h) | "
                    f"sources={apex['latest']['evidence_sources']} | "
                    f"snapshot_link={apex['linkage_status']} | "
                    f"paper_risk_allowed={apex['latest']['risk_allowed']} "
                    f"({apex['latest']['risk_reason']}) | execution_authorized=False"
                    if apex["latest"]
                    else f"No APEX decision records. {apex['error'] or ''}"
                )
                apex_table.rows = apex["rows"]
                apex_agent_table.rows = apex["agents"]
                chart = data["chartanalyzer"]
                chart_summary.text = (
                    f"ChartAnalyzer journal: {len(chart['rows'])} latest predictions sampled. "
                    + (
                        f"Latest {chart['latest']['key']} {chart['latest']['timeframe']} "
                        f"horizon={chart['latest']['horizon_h']}h | {chart['latest']['verdict']} / "
                        f"{chart['latest']['gate']} | raw P(up)={chart['latest']['p_up']} "
                        f"({chart['latest']['p_up_calibration']}, n={chart['latest']['p_up_samples']}) | "
                        f"market={chart['latest']['market_type']} | "
                        f"brackets_persisted={chart['latest']['has_brackets']} | "
                        f"futures_scenarios_in_sample={chart['futures_scenarios_persisted']} | "
                        f"snapshot_link={chart['linkage_status']}"
                        if chart["latest"]
                        else f"No ChartAnalyzer prediction records. {chart['error'] or ''}"
                    )
                )
                chart_table.rows = chart["rows"]
                edge = data["edge"]
                edge_state.text = f"Confirmed import batches: {edge['batches']}"
                edge_details.text = f"Last import: {_fmt_time(edge['last_import_ms'])} · inserted {edge['inserted']:,} · duplicates {edge['duplicates']:,} · conflicts {edge['conflicts']:,}"
                collector = data["collector"]
                collector_state.text = f"State: {collector['state']} | workers={collector['worker_count']} | feed={collector['feed_status']}"
                gate = collector.get("clock_gate") or {}
                collector_details.text = (
                    f"PIDs: {collector['worker_pids']} | updated {collector['updated_at'] or 'N/A'}\n"
                    f"Reason: {collector['reason']} | gate_cycle={gate.get('cycle_recorded_at', 'N/A')} | "
                    f"age_at_attestation={gate.get('cycle_age_seconds', 'N/A')}s | "
                    f"timestamp_ingestion_allowed={gate.get('timestamp_ingestion_allowed', False)}"
                )
                clock = data["clock"]
                ingestion_gate = clock.get("ingestion_gate") or {}
                clock_state.text = (
                    f"Cycle: {clock['state']} | ingestion gate: {ingestion_gate.get('status', 'UNKNOWN')} | "
                    f"allowed={ingestion_gate.get('timestamp_ingestion_allowed', False)}"
                )
                gate_reasons = ", ".join(ingestion_gate.get("reasons", [])) or "none"
                clock_details.text = (
                    f"Cycle: {clock['recorded_at'] or 'N/A'} ? offset={clock.get('offset_ms')} ms ? "
                    f"uncertainty={clock.get('uncertainty_ms')} ms ? groups={clock.get('independent_groups')} ? "
                    f"gate_cycle_age={ingestion_gate.get('cycle_age_seconds', 'N/A')}s ? "
                    f"gate_reasons={gate_reasons} ? PIT={clock.get('pit_certified', False)} ? "
                    f"execution={clock.get('execution_authorized', False)}"
                )
                await update_margin()
            except Exception as exc:
                updated.text = f"Snapshot error: {type(exc).__name__}: {exc}"

        refresh_button.on_click(lambda: asyncio.create_task(update(True)))
        await update()
        ui.timer(CACHE_SECONDS, lambda: asyncio.create_task(update()), active=True)


if __name__ in {"__main__", "__mp_main__"}:
    ui.run(
        title="ATLAS Margin Intelligence",
        host="127.0.0.1",
        port=8502,
        reload=False,
        show=False,
        storage_secret=_dashboard_storage_secret(),
    )
