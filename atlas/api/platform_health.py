"""Read-only health aggregation for the independent Quant platform services.

The aggregator never infers readiness from process presence. A service is ONLINE
only after its configured health endpoint returns a valid 2xx JSON response.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener


def _probe(service: str, url: str | None, timeout: float = 1.5) -> dict[str, Any]:
    if not url:
        return {
            "service": service,
            "status": "NOT_CONFIGURED",
            "checked_at": datetime.now(UTC).isoformat(),
        }
    request = Request(
        url, headers={"Accept": "application/json", "User-Agent": "Quant-Platform-Health/1.0"}
    )
    checked_at = datetime.now(UTC).isoformat()
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(request, timeout=timeout) as response:
            if not 200 <= response.status < 300:
                raise URLError(f"HTTP {response.status}")
            payload = json.loads(response.read(64_001).decode("utf-8"))
            if not isinstance(payload, dict) or not payload:
                raise ValueError("health response must be a non-empty JSON object")
            reported = str(payload.get("status", "")).lower()
            healthy = reported in {"ok", "online", "healthy"}
            result = {
                "service": service,
                "status": "ONLINE" if healthy else "DEGRADED",
                "http_status": response.status,
                "reported_status": payload.get("status"),
                "checked_at": checked_at,
            }
            if service == "apex":
                checks = payload.get("checks")
                if isinstance(checks, dict):
                    result["components"] = {
                        "collector": checks.get("collector", "NOT_REPORTED"),
                        "pit_store": checks.get("pit_store", "NOT_REPORTED"),
                        "safety": checks.get("safety", "NOT_REPORTED"),
                    }
                result["collector_last_status"] = payload.get("collector_last_status")
                result["pit_snapshot_count"] = payload.get("pit_snapshot_count")
                result["execution_authorized"] = payload.get("execution_authorized") is True
                result["order_routes_available"] = payload.get("order_routes_available") is True
            return result
    except (OSError, URLError, TimeoutError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return {"service": service, "status": "OFFLINE", "checked_at": checked_at}


def _readiness_probe(service: str, url: str | None, timeout: float = 1.5) -> dict[str, Any]:
    """Probe readiness separately from liveness; HTTP 503 is a blocked capability, not offline."""
    checked_at = datetime.now(UTC).isoformat()
    if not url:
        return {"status": "NOT_CONFIGURED", "checked_at": checked_at}
    request = Request(
        url, headers={"Accept": "application/json", "User-Agent": "Quant-Platform-Health/1.0"}
    )
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            payload = json.loads(response.read(64_001).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("readiness response must be a JSON object")
            if service == "apex":
                reported = str(payload.get("operational_status", "")).upper()
                status = (
                    "READY_WITH_LIMITATIONS"
                    if reported == "PAPER_RESEARCH_READY_WITH_LIMITATIONS"
                    else "READY"
                    if reported in {"READY", "PAPER_RESEARCH_READY"}
                    else "BLOCKED"
                )
                return {
                    "status": status,
                    "http_status": response.status,
                    "reported_status": payload.get("operational_status"),
                    "capabilities": payload.get("capabilities", {}),
                    "checked_at": checked_at,
                }
            reported = str(payload.get("status", "")).lower()
            status = (
                "READY"
                if reported == "ready"
                else "READY_WITH_LIMITATIONS"
                if reported == "ready_with_limitations"
                else "BLOCKED"
            )
            return {
                "status": status,
                "http_status": response.status,
                "reported_status": payload.get("status"),
                "database": payload.get("database"),
                "capabilities": payload.get("capabilities", {}),
                "checked_at": checked_at,
            }
    except HTTPError as exc:
        try:
            payload = json.loads(exc.read(64_001).decode("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
            payload = {}
        detail = payload.get("detail", payload) if isinstance(payload, dict) else {}
        return {
            "status": "BLOCKED",
            "http_status": exc.code,
            "detail": detail,
            "checked_at": checked_at,
        }
    except (OSError, URLError, TimeoutError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return {"status": "OFFLINE", "checked_at": checked_at}


def _specialist_runtime_status() -> dict[str, Any]:
    """Read the latest hash-chain-verified 15-agent timing record; never mutate it."""
    database = Path(os.getenv("ATLAS_DECISION_HISTORY_DB", "runtime/decision_history.sqlite3"))
    missing = {
        "runtime_state": "NOT_TRACKED",
        "last_run_at": None,
        "tracked_agents": 0,
        "failed_agents": [],
        "agent_timings": [],
        "model_classification": "DETERMINISTIC_HEURISTICS_UNVALIDATED",
    }
    if not database.is_file():
        return missing
    try:
        from atlas.analysis.decision_history import recent_history, verify_history

        integrity = verify_history(database)
        if integrity.get("valid") is not True or integrity.get("reason") != "ok":
            return {
                **missing,
                "runtime_state": "INTEGRITY_BLOCKED",
                "journal_integrity": integrity.get("reason"),
            }
        rows = recent_history(limit=1, database=database)
        if not rows:
            return missing
        row = rows[0]
        recorded = datetime.fromisoformat(str(row["recorded_at"]))
        if recorded.tzinfo is None or recorded.utcoffset() is None:
            return {**missing, "runtime_state": "INVALID_TIMESTAMP"}
        age = (datetime.now(UTC) - recorded.astimezone(UTC)).total_seconds()
        reports = json.loads(row["specialists_json"])
        from atlas.agents.orchestrator import WEIGHTS

        expected = set(WEIGHTS)
        if not isinstance(reports, list) or len(reports) != 15:
            return {
                **missing,
                "runtime_state": "INCOMPLETE_ROSTER",
                "last_run_at": recorded.isoformat(),
            }
        names = [item.get("agent") for item in reports if isinstance(item, dict)]
        durations = [item.get("execution_ms") for item in reports if isinstance(item, dict)]
        if len(names) != 15 or set(names) != expected or len(set(names)) != 15:
            return {
                **missing,
                "runtime_state": "ROSTER_MISMATCH",
                "last_run_at": recorded.isoformat(),
            }
        if len(durations) != 15 or any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not isfinite(float(value))
            or value < 0
            for value in durations
        ):
            return {
                **missing,
                "runtime_state": "TIMING_EVIDENCE_MISSING",
                "last_run_at": recorded.isoformat(),
            }
        failed = [
            item["agent"]
            for item in reports
            if item.get("veto") is True
            or item.get("eligible") is not True
            and item.get("side") != "HOLD"
        ]
        state = "TRACKED" if -5 <= age <= 300 else "STALE"
        agent_timings = [
            {
                "agent_id": item["agent"],
                "execution_ms": round(float(item["execution_ms"]), 3),
                "side": item.get("side", "UNKNOWN"),
                "state": (
                    "VETOED" if item.get("veto") is True
                    else "ELIGIBLE" if item.get("eligible") is True
                    else "HOLD_OR_INELIGIBLE"
                ),
            }
            for item in reports
        ]
        return {
            "runtime_state": state,
            "last_run_at": recorded.isoformat(),
            "age_seconds": round(max(0.0, age), 3),
            "tracked_agents": 15,
            "failed_agents": failed,
            "agent_timings": agent_timings,
            "journal_integrity": "PASS",
            "model_classification": "DETERMINISTIC_HEURISTICS_UNVALIDATED",
        }
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return {**missing, "runtime_state": "READ_ERROR"}


def platform_health() -> dict[str, Any]:
    """Return truthful status for Atlas, APEX and ChartAnalyzer without side effects."""
    atlas = {
        "service": "atlas",
        "status": "ONLINE",
        "reported_status": "online",
        "checked_at": datetime.now(UTC).isoformat(),
        "dry_run": True,
        "live_trading_enabled": False,
        "execution_authorized": False,
    }
    apex = _probe(
        "apex",
        os.getenv("APEX_HEALTH_URL", "http://127.0.0.1:8787/health").strip() or None,
    )
    chart = _probe(
        "chartanalyzer",
        os.getenv("CHARTANALYZER_HEALTH_URL", "http://127.0.0.1:8010/api/v1/health").strip(),
    )
    apex["readiness"] = _readiness_probe(
        "apex",
        os.getenv("APEX_READINESS_URL", "http://127.0.0.1:8787/api/readiness").strip() or None,
    )
    chart["readiness"] = _readiness_probe(
        "chartanalyzer",
        os.getenv(
            "CHARTANALYZER_READINESS_URL", "http://127.0.0.1:8010/api/v1/ready"
        ).strip()
        or None,
    )
    from atlas.agents.orchestrator import WEIGHTS

    specialist_runtime = _specialist_runtime_status()
    atlas["specialists"] = {
        "registered": len(WEIGHTS),
        **specialist_runtime,
        "execution_authority": False,
    }
    services = [apex, atlas, chart]
    statuses = {item["status"] for item in services}
    apex_components = apex.get("components", {})
    components = {
        "collector": apex_components.get("collector", "NOT_CONFIGURED"),
        "pit_store": apex_components.get("pit_store", "NOT_CONFIGURED"),
        "data_quality": "NOT_REPORTED",
        "chartanalyzer_readiness": chart.get("readiness", {}).get("status", "NOT_REPORTED"),
        "apex_readiness": apex.get("readiness", {}).get("status", "NOT_REPORTED"),
        "specialists": {"registered": len(WEIGHTS), **specialist_runtime},
        "risk_gate": "NOT_EXPOSED",
        "paper_execution": "DISABLED",
    }
    service_status = (
        "ONLINE"
        if statuses == {"ONLINE"}
        else ("OFFLINE" if statuses == {"OFFLINE"} else "DEGRADED")
    )

    # Service reachability is not the same as operational readiness. Keep the
    # distinction explicit so healthy HTTP processes cannot mask missing gates.
    operational_blockers: list[str] = []
    operational_warnings: list[str] = []
    if components["chartanalyzer_readiness"] == "READY_WITH_LIMITATIONS":
        operational_warnings.append("CHARTANALYZER_DURABLE_LIQUIDATION_PERSISTENCE_DISABLED")
    if components["collector"] not in {"READY", "RUNNING", "ACCEPTED"}:
        operational_blockers.append("COLLECTOR_NOT_CERTIFIED")
    if components["pit_store"] not in {"CONNECTED_READ_ONLY", "CONNECTED"}:
        operational_blockers.append("PIT_STORE_NOT_CERTIFIED")
    if components["data_quality"] not in {"PASS", "READY", "CERTIFIED"}:
        operational_blockers.append("DATA_QUALITY_NOT_CERTIFIED")
    specialist_state = components["specialists"].get("runtime_state")
    if specialist_state != "TRACKED":
        operational_blockers.append("SPECIALIST_RUNTIME_NOT_TRACKED")
    if (
        components["specialists"].get("model_classification")
        == "DETERMINISTIC_HEURISTICS_UNVALIDATED"
    ):
        operational_blockers.append("SPECIALIST_MODELS_NOT_VALIDATED")
    if components["risk_gate"] not in {"READY", "PASS", "CERTIFIED"}:
        operational_blockers.append("RISK_GATE_NOT_CERTIFIED")
    if components["paper_execution"] not in {"READY", "ACTIVE", "HEALTHY"}:
        operational_blockers.append("PAPER_EXECUTION_NOT_READY")
    if components["apex_readiness"] not in {"READY", "READY_WITH_LIMITATIONS"}:
        operational_blockers.append("APEX_READINESS_BLOCKED")
    if components["chartanalyzer_readiness"] not in {"READY", "READY_WITH_LIMITATIONS"}:
        operational_blockers.append("CHARTANALYZER_READINESS_BLOCKED")

    overall = (
        "OFFLINE"
        if service_status == "OFFLINE"
        else "ONLINE"
        if service_status == "ONLINE" and not operational_blockers
        else "DEGRADED"
    )
    return {
        "schema_version": "quant-platform.service-health.v1",
        "overall_status": overall,
        "service_status": service_status,
        "operational_readiness": "READY" if not operational_blockers else "BLOCKED",
        "operational_blockers": operational_blockers,
        "operational_warnings": operational_warnings,
        "checked_at": datetime.now(UTC).isoformat(),
        "services": services,
        "components": components,
        "execution_mode": "READ_ONLY_RESEARCH_PAPER",
        "execution_authorized": False,
        "order_routes_available": False,
    }
