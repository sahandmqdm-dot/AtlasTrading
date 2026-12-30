"""Local research API for Atlas desktop, mobile and shared-snapshot analysis.

The API has no exchange client, wallet access, order endpoint, or live-execution
capability. Shared-snapshot analysis may append local decision-history/audit data.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import math
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from atlas.agents.orchestrator import WEIGHTS
from atlas.api.ohlcv_routes import market_data_ohlcv
from atlas.api.platform_health import platform_health
from atlas.config import settings


def _apex_export_worker_count() -> int:
    raw = os.getenv("ATLAS_APEX_EXPORT_WORKERS", "32")
    try:
        workers = int(raw)
    except ValueError as exc:
        raise RuntimeError("ATLAS_APEX_EXPORT_WORKERS must be an integer") from exc
    if not 8 <= workers <= 48:
        raise RuntimeError("ATLAS_APEX_EXPORT_WORKERS must be between 8 and 48")
    return workers


# Isolate high-volume PIT export from Starlette's shared 40-token thread limiter.
# Each request uses a bounded provider executor; no order or account routes use this pool.
_APEX_EXPORT_EXECUTOR = ThreadPoolExecutor(
    max_workers=_apex_export_worker_count(),
    thread_name_prefix="atlas-apex-pit-export",
)
_APEX_BULK_CONTEXT_LOCK = threading.Lock()
_APEX_BULK_CONTEXT_CACHE: dict[str, Any] | None = None
_APEX_BULK_CONTEXT_CACHED_AT = 0.0
_APEX_BULK_CONTEXT_TTL_SECONDS = 15.0


ACTIVE_FUTURES_SYMBOLS = frozenset({
    "BTCUSDT", "ETHUSDT", "ZECUSDT", "SOLUSDT", "XRPUSDT", "NEARUSDT",
})

# Canonical research symbols mapped to the exact symbols stored per venue.
# KuCoin BTC linear perpetual is XBTUSDTM; do not normalize it to BTCUSDTM.
PERPETUAL_SYMBOL_BY_VENUE = {
    "BTCUSDT": {"bitget": "BTCUSDT", "gate": "BTC_USDT", "kucoin": "XBTUSDTM", "mexc": "BTC_USDT", "okx": "BTC-USDT-SWAP"},
    "ETHUSDT": {"bitget": "ETHUSDT", "gate": "ETH_USDT", "kucoin": "ETHUSDTM", "mexc": "ETH_USDT", "okx": "ETH-USDT-SWAP"},
    "ZECUSDT": {"bitget": "ZECUSDT", "gate": "ZEC_USDT", "kucoin": "ZECUSDTM", "mexc": "ZEC_USDT", "okx": "ZEC-USDT-SWAP"},
    "SOLUSDT": {"bitget": "SOLUSDT", "gate": "SOL_USDT", "kucoin": "SOLUSDTM", "mexc": "SOL_USDT", "okx": "SOL-USDT-SWAP"},
    "XRPUSDT": {"bitget": "XRPUSDT", "gate": "XRP_USDT", "kucoin": "XRPUSDTM", "mexc": "XRP_USDT", "okx": "XRP-USDT-SWAP"},
    "NEARUSDT": {"bitget": "NEARUSDT", "gate": "NEAR_USDT", "kucoin": "NEARUSDTM", "mexc": "NEAR_USDT", "okx": "NEAR-USDT-SWAP"},
}


def _cached_okx_bulk_context(assembler: Any) -> dict[str, Any]:
    global _APEX_BULK_CONTEXT_CACHE, _APEX_BULK_CONTEXT_CACHED_AT
    with _APEX_BULK_CONTEXT_LOCK:
        now = time.monotonic()
        if (
            _APEX_BULK_CONTEXT_CACHE is not None
            and now - _APEX_BULK_CONTEXT_CACHED_AT < _APEX_BULK_CONTEXT_TTL_SECONDS
        ):
            return _APEX_BULK_CONTEXT_CACHE
        context = assembler.fetch_bulk_context()
        _APEX_BULK_CONTEXT_CACHE = context
        _APEX_BULK_CONTEXT_CACHED_AT = time.monotonic()
        return context


def _jsonable_profile(profile: Any) -> dict[str, Any]:
    return {
        "bot_id": profile.bot_id,
        "strategy": profile.strategy,
        "symbols": list(profile.symbols),
        "timeframes": list(profile.timeframes),
        "min_confidence": profile.min_confidence,
        "enabled": profile.enabled,
        "allowed_directions": [item.value for item in profile.allowed_directions],
        "execution_mode": "PAPER_ONLY",
    }


def _authorized(request: Request) -> bool:
    token = request.app.state.api_token
    if not token:
        # Tokenless mode is permitted only while the server is loopback-bound.
        return True
    supplied = request.headers.get("authorization", "")
    scheme, _, value = supplied.partition(" ")
    return scheme.lower() == "bearer" and bool(value) and hmac.compare_digest(value, token)


def _deny(request: Request) -> JSONResponse | None:
    if _authorized(request):
        return None
    return JSONResponse(
        {"error": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
    )


def _market_data_read_denied(request: Request) -> JSONResponse | None:
    """Accept the main API token or a dedicated read-only market-data token."""
    if _authorized(request):
        return None
    tokens = (os.getenv("ATLAS_READONLY_TOKEN", ""), os.getenv("CHARTANALYZER_READONLY_TOKEN", ""))
    supplied = request.headers.get("authorization", "")
    scheme, _, value = supplied.partition(" ")
    if scheme.lower() == "bearer" and value and any(
        len(token) >= 32 and hmac.compare_digest(value, token) for token in tokens
    ):
        return None
    return _deny(request)

def _clock_authority_denied(request: Request) -> JSONResponse | None:
    """Allow the normal Atlas API token or a dedicated read-only clock consumer token."""
    if _authorized(request):
        return None
    dedicated_tokens = (
        os.getenv("ATLAS_CLOCK_AUTHORITY_TOKEN", ""),
        os.getenv("CHARTANALYZER_READONLY_TOKEN", ""),
    )
    supplied = request.headers.get("authorization", "")
    scheme, _, value = supplied.partition(" ")
    if scheme.lower() == "bearer" and value and any(
        len(token) >= 32 and hmac.compare_digest(value, token)
        for token in dedicated_tokens
    ):
        return None
    return _deny(request)


def _market_data_error_status(exc: Exception) -> tuple[int, str]:
    """Map upstream transport/server failures separately from invalid snapshot input."""
    detail = " ".join(str(exc).split()).lower()
    if isinstance(exc, TimeoutError) or "timed out" in detail or "timeout" in detail:
        return 504, "UPSTREAM_TIMEOUT"
    if "http 504 from upstream" in detail:
        return 504, "UPSTREAM_TIMEOUT"
    transport_markers = (
        "urlopen error",
        "winerror",
        "connection refused",
        "connection reset",
        "connection aborted",
        "remote end closed connection",
        "temporary failure in name resolution",
        "name or service not known",
        "getaddrinfo failed",
        "network is unreachable",
        "no route to host",
    )
    if any(marker in detail for marker in transport_markers):
        return 503, "UPSTREAM_UNAVAILABLE"
    if "http 503 from upstream" in detail or "http 429" in detail or "rate limit" in detail:
        return 503, "UPSTREAM_UNAVAILABLE"
    if any(f"http {code} from upstream" in detail for code in range(500, 600)):
        return 502, "UPSTREAM_BAD_GATEWAY"
    if "cloudflare" in detail or "access denied by upstream" in detail:
        return 502, "UPSTREAM_ACCESS_BLOCKED"
    if "unavailable" in detail or "network" in detail or isinstance(exc, OSError):
        return 503, "UPSTREAM_UNAVAILABLE"
    return 422, "SNAPSHOT_REJECTED"


async def health(request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "status": "online",
            "service": "atlas-shared-api",
            "api_version": "1",
            "api_capabilities": [
                "clock-health-diagnostic.v1",
                "https-clock-health-diagnostic.v1",
                "local-time-health-gate.v1",
                "clock-health-history.v1",
                "clock-health-summary.v1",
                "clock-authority-status.v1",
                "clock-authority-ingestion-gate.v1",
                "order-book-pit-gate.v1",
                "apex-snapshot-research.v1",
                "futures-universe-catalog.v1",
                "canonical-market-events-read.v1",
                "canonical-ohlcv-read.v1",
                "market-context.v1",
            ],
            "runtime": "windows-or-cross-platform",
            "dry_run": True,
            "live_trading_enabled": False,
            "mode": "read-only-research-paper",
        }
    )


async def market_context(request: Request) -> JSONResponse:
    """Return validated market identity and provider capabilities; never fetch or trade."""
    denied = _deny(request)
    if denied:
        return denied
    from atlas.market_data.market_context import MarketContext

    mode = request.query_params.get("mode", "")
    symbol = request.query_params.get("symbol", "")
    try:
        context = MarketContext.create(mode, symbol)
    except ValueError as exc:
        return JSONResponse(
            {"error": str(exc), "error_code": "INVALID_MARKET_CONTEXT",
             "execution_authorized": False, "order_routes_available": False},
            status_code=422,
        )
    return JSONResponse(
        {"schema": "atlas.market-context.v1", **context.as_dict(),
         "read_only": True, "execution_authorized": False,
         "order_routes_available": False}
    )


async def clock_health(request: Request) -> JSONResponse:
    """Explicit, read-only provider clock diagnostic; never a PIT certification gate."""
    denied = _deny(request)
    if denied:
        return denied
    from datetime import UTC, datetime
    from sqlite3 import Error as SQLiteError

    from atlas.market_data.clock_health_store import ClockHealthSample, ClockHealthStore
    from atlas.market_data.okx import OKXMarketDataError, OKXMarketDataProvider

    try:
        measurement = OKXMarketDataProvider().clock_health()
    except (OKXMarketDataError, OSError, TimeoutError, ValueError) as exc:
        detail = " ".join(str(exc).split())[:240]
        return JSONResponse(
            {
                "provider": "okx",
                "status": "UNAVAILABLE",
                "error_code": "CLOCK_HEALTH_UNAVAILABLE",
                "detail": detail,
                "diagnostic_only": True,
                "pit_certified": False,
                "pit_gate_passed": False,
                "execution_authorized": False,
            },
            status_code=503,
        )

    try:
        store = ClockHealthStore(request.app.state.data_dir / "clock_health.sqlite3")
    except SQLiteError as exc:
        detail = " ".join(str(exc).split())[:200]
        return JSONResponse(
            {
                "provider": "okx",
                "status": "EVIDENCE_STORE_UNAVAILABLE",
                "error_code": "CLOCK_EVIDENCE_PERSISTENCE_FAILED",
                "detail": detail,
                "diagnostic_only": True,
                "pit_certified": False,
                "pit_gate_passed": False,
                "execution_authorized": False,
            },
            status_code=503,
        )
    try:
        sample = ClockHealthSample(
            provider=measurement["provider"],
            status=measurement["status"],
            provider_time=measurement["provider_time"],
            local_midpoint=measurement["local_midpoint"],
            offset_ms=measurement["offset_ms"],
            round_trip_ms=measurement["round_trip_ms"],
            uncertainty_ms=measurement["uncertainty_ms"],
            recorded_at=datetime.now(UTC).isoformat(),
        )
        inserted = store.append(sample)
        valid, checked, broken_sequence = store.verify()
        if not valid:
            raise ValueError(f"clock journal integrity failure at sequence {broken_sequence}")
    except (ValueError, SQLiteError) as exc:
        detail = " ".join(str(exc).split())[:200]
        return JSONResponse(
            {
                "provider": "okx",
                "status": "EVIDENCE_STORE_UNAVAILABLE",
                "error_code": "CLOCK_EVIDENCE_PERSISTENCE_FAILED",
                "detail": detail,
                "diagnostic_only": True,
                "pit_certified": False,
                "pit_gate_passed": False,
                "execution_authorized": False,
            },
            status_code=503,
        )
    finally:
        store.close()

    return JSONResponse(
        {
            **measurement,
            "evidence_persisted": True,
            "evidence_inserted": inserted,
            "journal_integrity": "VALID",
            "journal_records_verified": checked,
            "diagnostic_only": True,
            "pit_certified": False,
            "pit_gate_passed": False,
            "execution_authorized": False,
        }
    )



async def https_clock_health(request: Request) -> JSONResponse:
    """Collect one independent HTTPS UTC diagnostic; never adjusts or certifies the clock."""
    denied = _deny(request)
    if denied:
        return denied
    from sqlite3 import Error as SQLiteError

    from atlas.market_data.clock_health_store import ClockHealthStore
    from atlas.market_data.https_time_monitor import collect_https_clock_sample

    try:
        sample = collect_https_clock_sample()
    except (RuntimeError, OSError, TimeoutError, ValueError) as exc:
        return JSONResponse(
            {"provider": "timeapi_io", "status": "UNAVAILABLE",
             "error_code": "HTTPS_CLOCK_UNAVAILABLE",
             "detail": " ".join(str(exc).split())[:200],
             "diagnostic_only": True, "pit_certified": False,
             "pit_gate_passed": False, "execution_authorized": False},
            status_code=503,
        )

    try:
        store = ClockHealthStore(request.app.state.data_dir / "clock_health.sqlite3")
        try:
            inserted = store.append(sample)
            valid, checked, broken = store.verify()
            if not valid:
                raise ValueError(f"clock journal integrity failure at sequence {broken}")
        finally:
            store.close()
    except (ValueError, SQLiteError) as exc:
        return JSONResponse(
            {"provider": "timeapi_io", "status": "EVIDENCE_STORE_UNAVAILABLE",
             "error_code": "CLOCK_EVIDENCE_PERSISTENCE_FAILED",
             "detail": " ".join(str(exc).split())[:200],
             "diagnostic_only": True, "pit_certified": False,
             "pit_gate_passed": False, "execution_authorized": False},
            status_code=503,
        )

    return JSONResponse(
        {**sample.normalized(), "evidence_persisted": True,
         "evidence_inserted": inserted, "journal_integrity": "VALID",
         "journal_records_verified": checked, "diagnostic_only": True,
         "pit_certified": False, "pit_gate_passed": False,
         "execution_authorized": False}
    )

async def clock_health_history(request: Request) -> JSONResponse:
    """Read and verify persisted clock diagnostics without creating a missing journal."""
    denied = _deny(request)
    if denied:
        return denied
    try:
        limit = int(request.query_params.get("limit", "100"))
        if not 1 <= limit <= 1000:
            raise ValueError
    except ValueError:
        return JSONResponse({"error": "limit must be an integer between 1 and 1000"}, status_code=422)
    path = request.app.state.data_dir / "clock_health.sqlite3"
    if not path.exists():
        return JSONResponse(
            {"samples": [], "count": 0, "integrity": "NOT_INITIALIZED",
             "diagnostic_only": True, "pit_certified": False}
        )

    from atlas.market_data.clock_health_store import ClockHealthStore

    store = ClockHealthStore(path)
    try:
        valid, checked, broken_sequence = store.verify()
        if not valid:
            return JSONResponse(
                {"samples": [], "count": checked, "integrity": "BROKEN",
                 "broken_sequence": broken_sequence, "diagnostic_only": True,
                 "pit_certified": False},
                status_code=503,
            )
        samples = store.recent(limit)
        return JSONResponse(
            {"samples": samples, "count": checked, "returned": len(samples),
             "integrity": "VALID", "diagnostic_only": True, "pit_certified": False,
             "pit_gate_passed": False, "execution_authorized": False}
        )
    finally:
        store.close()


async def clock_drift_summary(request: Request) -> JSONResponse:
    """Return descriptive rolling clock statistics; no threshold policy is implied."""
    denied = _deny(request)
    if denied:
        return denied
    from sqlite3 import Error as SQLiteError

    from atlas.market_data.clock_drift_monitor import summarize_clock_samples
    from atlas.market_data.clock_health_store import ClockHealthStore

    try:
        limit = int(request.query_params.get("limit", "500"))
        if not 1 <= limit <= 10000:
            raise ValueError
    except ValueError:
        return JSONResponse({"error": "limit must be an integer between 1 and 10000"}, status_code=422)
    path = request.app.state.data_dir / "clock_health.sqlite3"
    if not path.exists():
        return JSONResponse(summarize_clock_samples([]))
    try:
        store = ClockHealthStore(path)
    except SQLiteError:
        return JSONResponse(
            {"status": "UNAVAILABLE", "error_code": "CLOCK_EVIDENCE_STORE_UNAVAILABLE",
             "diagnostic_only": True, "pit_certified": False,
             "pit_gate_passed": False, "execution_authorized": False}, status_code=503
        )
    try:
        valid, checked, broken_sequence = store.verify()
        if not valid:
            return JSONResponse(
                {"status": "UNAVAILABLE", "integrity": "BROKEN", "checked": checked,
                 "broken_sequence": broken_sequence, "diagnostic_only": True,
                 "pit_certified": False, "pit_gate_passed": False,
                 "execution_authorized": False}, status_code=503
            )
        all_samples = store.recent(limit)
        okx_samples = [sample for sample in all_samples if sample.get("provider") == "okx"]
        summary = summarize_clock_samples(okx_samples)
        summary["ignored_non_okx_samples"] = len(all_samples) - len(okx_samples)
        return JSONResponse({**summary, "integrity": "VALID", "journal_records_verified": checked})
    except (ValueError, SQLiteError):
        return JSONResponse(
            {"status": "UNAVAILABLE", "error_code": "CLOCK_DRIFT_SUMMARY_FAILED",
             "diagnostic_only": True, "pit_certified": False,
             "pit_gate_passed": False, "execution_authorized": False}, status_code=503
        )
    finally:
        store.close()


async def local_time_health_gate(request: Request) -> JSONResponse:
    """Evaluate local timestamping health; this is never PIT certification."""
    denied = _deny(request)
    if denied:
        return denied
    import subprocess
    from datetime import UTC, datetime

    from atlas.market_data.clock_health_store import ClockHealthStore
    from atlas.market_data.time_health_gate import (
        evaluate_time_health_gate,
        parse_w32tm_status,
    )

    windows_time = {
        "synchronized": False,
        "source": None,
        "stratum": 0,
        "last_successful_sync_at": None,
    }
    if os.name == "nt":
        try:
            completed = subprocess.run(
                ["w32tm", "/query", "/status"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=3, check=False,
            )
            if completed.returncode == 0:
                windows_time = parse_w32tm_status(completed.stdout)
        except (OSError, subprocess.TimeoutExpired):
            pass

    path = request.app.state.data_dir / "clock_health.sqlite3"
    if not path.exists():
        result = evaluate_time_health_gate([], windows_time)
        result["reasons"] = list(dict.fromkeys(["CLOCK_EVIDENCE_STORE_MISSING", *result["reasons"]]))
        result["status"] = "BLOCKED"
        result["timestamp_ingestion_allowed"] = False
        return JSONResponse(result, status_code=503)
    try:
        store = ClockHealthStore(path)
        try:
            valid, checked, broken = store.verify()
            if not valid:
                return JSONResponse(
                    {"schema": "atlas.local-time-health-gate.v1", "status": "BLOCKED",
                     "timestamp_ingestion_allowed": False,
                     "reasons": ["CLOCK_JOURNAL_INTEGRITY_BROKEN"],
                     "journal_records_verified": checked, "broken_sequence": broken,
                     "diagnostic_only": True, "pit_certified": False,
                     "pit_gate_passed": False, "execution_authorized": False},
                    status_code=503,
                )
            samples = store.recent(100)
        finally:
            store.close()
    except (OSError, ValueError):
        return JSONResponse(
            {"schema": "atlas.local-time-health-gate.v1", "status": "BLOCKED",
             "timestamp_ingestion_allowed": False,
             "reasons": ["CLOCK_EVIDENCE_STORE_UNAVAILABLE"],
             "diagnostic_only": True, "pit_certified": False,
             "pit_gate_passed": False, "execution_authorized": False},
            status_code=503,
        )
    result = evaluate_time_health_gate(samples, windows_time, now=datetime.now(UTC))
    result["journal_integrity"] = "VALID"
    result["journal_records_verified"] = checked
    return JSONResponse(result, status_code=200 if result["timestamp_ingestion_allowed"] else 503)


async def clock_authority_status(request: Request) -> JSONResponse:
    """Expose the latest hash-verified Clock Authority cycle; never runs network probes."""
    denied = _clock_authority_denied(request)
    if denied:
        return denied
    from sqlite3 import Error as SQLiteError

    from atlas.market_data.clock_authority.journal import read_latest_cycle

    path = request.app.state.data_dir / "clock_authority.sqlite3"
    try:
        result = read_latest_cycle(path)
    except (OSError, SQLiteError, ValueError):
        return JSONResponse(
            {"schema": "atlas.clock-authority.status.v1", "status": "UNAVAILABLE",
             "journal_integrity": "UNAVAILABLE", "timestamp_ingestion_allowed": False,
             "pit_certified": False, "pit_gate_passed": False,
             "execution_authorized": False, "live_trading_enabled": False},
            status_code=503,
        )
    cycle = result.get("cycle")
    previous_cycle = result.get("previous_cycle")
    policy = cycle.get("policy", {}) if isinstance(cycle, dict) else {}
    consensus = policy.get("consensus")
    previous_policy = previous_cycle.get("policy", {}) if isinstance(previous_cycle, dict) else {}
    previous_consensus = previous_policy.get("consensus")
    offset_drift_ms = None
    current_offset = consensus.get("offset_ms") if isinstance(consensus, dict) else None
    previous_offset = previous_consensus.get("offset_ms") if isinstance(previous_consensus, dict) else None
    if (
        isinstance(current_offset, (int, float)) and not isinstance(current_offset, bool)
        and isinstance(previous_offset, (int, float)) and not isinstance(previous_offset, bool)
        and math.isfinite(current_offset) and math.isfinite(previous_offset)
    ):
        offset_drift_ms = round(current_offset - previous_offset, 3)
    ingestion_gate = _evaluate_clock_authority_ingestion_gate(
        request.app.state.data_dir, journal_snapshot=result
    )
    payload = {
        "schema": "atlas.clock-authority.status.v1",
        "status": result["status"],
        "ingestion_gate": ingestion_gate,
        "journal_integrity": result["journal_integrity"],
        "journal_records_verified": result["records"],
        "broken_sequence": result.get("broken_sequence"),
        "last_cycle": cycle,
        "observations": result.get("observations", []),
        "offset_drift_ms": offset_drift_ms,
        "windows_sync_age_seconds": policy.get("windows_sync_age_seconds"),
        "windows_sync_max_age_seconds": policy.get("windows_sync_max_age_seconds"),
        "timestamp_ingestion_allowed": policy.get("timestamp_ingestion_allowed") is True,
        "authority_policy_status": policy.get("status", "NOT_EVALUATED"),
        "authority_policy_reasons": policy.get("reasons", ["CLOCK_AUTHORITY_CYCLE_MISSING"]),
        "authority_policy_warnings": policy.get("warnings", []),
        "windows_root_dispersion_seconds": policy.get("windows_root_dispersion_seconds"),
        "consensus": policy.get("consensus"),
        "pit_certified": False,
        "pit_gate_passed": False,
        "execution_authorized": False,
        "live_trading_enabled": False,
    }
    return JSONResponse(payload, status_code=503 if result["journal_integrity"] == "BROKEN" else 200)


def _evaluate_clock_authority_ingestion_gate(
    data_dir: Path, *, now=None, journal_snapshot: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Evaluate the central Clock Authority contract for local PIT timestamping."""
    from datetime import UTC, datetime
    from sqlite3 import Error as SQLiteError

    from atlas.market_data.clock_authority.journal import read_latest_cycle

    reasons: list[str] = []
    try:
        max_age_seconds = float(os.getenv("ATLAS_CLOCK_AUTHORITY_MAX_AGE_SECONDS", "180"))
    except (TypeError, ValueError, OverflowError):
        max_age_seconds = float("nan")
    if not math.isfinite(max_age_seconds) or not 30.0 <= max_age_seconds <= 600.0:
        reasons.append("CLOCK_AUTHORITY_MAX_AGE_CONFIG_INVALID")
        max_age_seconds = 180.0

    try:
        result = (
            journal_snapshot
            if isinstance(journal_snapshot, dict)
            else read_latest_cycle(data_dir / "clock_authority.sqlite3")
        )
    except (OSError, SQLiteError, ValueError):
        result = {
            "status": "UNAVAILABLE",
            "journal_integrity": "UNAVAILABLE",
            "records": 0,
            "cycle": None,
            "observations": [],
        }
        reasons.append("CLOCK_AUTHORITY_JOURNAL_UNAVAILABLE")

    integrity = result.get("journal_integrity")
    records = result.get("records", 0)
    if integrity != "VALID" or not isinstance(records, int) or records < 1:
        reasons.append("CLOCK_AUTHORITY_JOURNAL_NOT_VALID")
    if result.get("status") != "AVAILABLE":
        reasons.append("CLOCK_AUTHORITY_CYCLE_NOT_AVAILABLE")

    cycle = result.get("cycle")
    if not isinstance(cycle, dict) or cycle.get("type") != "AUTHORITY_CYCLE":
        reasons.append("CLOCK_AUTHORITY_CYCLE_MISSING")
        cycle = {}

    recorded_at = cycle.get("recorded_at")
    cycle_age_seconds = None
    try:
        cycle_time = datetime.fromisoformat(recorded_at)
        if cycle_time.tzinfo is None or cycle_time.utcoffset() is None:
            raise ValueError("naive cycle timestamp")
        reference_time = now or datetime.now(UTC)
        if reference_time.tzinfo is None or reference_time.utcoffset() is None:
            raise ValueError("naive reference time")
        cycle_age_seconds = (reference_time - cycle_time.astimezone(UTC)).total_seconds()
        if cycle_age_seconds < -5.0 or cycle_age_seconds > max_age_seconds:
            reasons.append("CLOCK_AUTHORITY_CYCLE_STALE")
    except (TypeError, ValueError, OverflowError):
        reasons.append("CLOCK_AUTHORITY_CYCLE_TIMESTAMP_INVALID")

    policy = cycle.get("policy")
    if not isinstance(policy, dict):
        policy = {}
        reasons.append("CLOCK_AUTHORITY_POLICY_MISSING")
    if policy.get("status") != "PASS_FOR_LOCAL_TIMESTAMPING":
        reasons.append("CLOCK_AUTHORITY_POLICY_BLOCKED")
        policy_reasons = policy.get("reasons", [])
        if isinstance(policy_reasons, list):
            reasons.extend(
                f"CLOCK_POLICY:{str(item)[:80]}" for item in policy_reasons[:8]
            )
    if policy.get("timestamp_ingestion_allowed") is not True:
        reasons.append("CLOCK_AUTHORITY_TIMESTAMP_INGESTION_BLOCKED")

    consensus = policy.get("consensus")
    if not isinstance(consensus, dict):
        consensus = {}
        reasons.append("CLOCK_AUTHORITY_CONSENSUS_MISSING")
    accepted_sources = consensus.get("accepted_sources")
    if (
        consensus.get("status") != "CONSENSUS"
        or not isinstance(accepted_sources, list)
        or len(set(item for item in accepted_sources if isinstance(item, str))) < 2
    ):
        reasons.append("CLOCK_AUTHORITY_CONSENSUS_QUORUM_MISSING")

    observations = result.get("observations", [])
    if not isinstance(observations, list):
        observations = []
    accepted_ids = {
        item for item in accepted_sources if isinstance(item, str)
    } if isinstance(accepted_sources, list) else set()
    accepted_observations = [
        item for item in observations
        if isinstance(item, dict)
        and item.get("source_id") in accepted_ids
        and item.get("independence_verified") is True
        and isinstance(item.get("independence_group"), str)
        and item.get("independence_group")
    ]
    independent_groups = {
        item["independence_group"] for item in accepted_observations
    }
    declared_groups = consensus.get("independent_groups")
    if (
        isinstance(declared_groups, bool)
        or not isinstance(declared_groups, int)
        or declared_groups < 2
        or len(independent_groups) < 2
        or len(accepted_observations) < 2
    ):
        reasons.append("CLOCK_AUTHORITY_INDEPENDENCE_EVIDENCE_INSUFFICIENT")

    # Do not let a single lucky/partial probe cycle open the ingestion gate.
    # Require three consecutive, fresh, independently verified quorums.
    recent_cycles = result.get("recent_cycles", [])
    stable_cycles = recent_cycles[-3:] if isinstance(recent_cycles, list) else []
    stable = len(stable_cycles) == 3
    # Historical quorum cycles form a stability window; the latest cycle has
    # already passed the stricter max_age_seconds freshness check above.
    stability_max_age_seconds = max(300.0, max_age_seconds * 2.0)
    previous_cycle_time = None
    for entry in stable_cycles:
        stable_cycle = entry.get("cycle", {}) if isinstance(entry, dict) else {}
        stable_policy = stable_cycle.get("policy", {}) if isinstance(stable_cycle, dict) else {}
        stable_consensus = stable_policy.get("consensus", {}) if isinstance(stable_policy, dict) else {}
        stable_ids = stable_consensus.get("accepted_sources", [])
        stable_observations = entry.get("observations", []) if isinstance(entry, dict) else []
        stable_groups = {
            item.get("independence_group") for item in stable_observations
            if isinstance(item, dict) and item.get("source_id") in stable_ids
            and item.get("independence_verified") is True
            and isinstance(item.get("independence_group"), str)
            and item.get("independence_group")
        }
        try:
            stable_time = datetime.fromisoformat(stable_cycle["recorded_at"])
            if stable_time.tzinfo is None or stable_time.utcoffset() is None:
                raise ValueError("naive cycle time")
            stable_time = stable_time.astimezone(UTC)
            stable_age = ((now or datetime.now(UTC)).astimezone(UTC) - stable_time).total_seconds()
            stable_uncertainty = float(stable_consensus.get("uncertainty_ms"))
            if (previous_cycle_time is not None
                    and not 0 < (stable_time - previous_cycle_time).total_seconds() <= 120):
                stable = False
            previous_cycle_time = stable_time
            if (stable_age < -5 or stable_age > stability_max_age_seconds
                    or stable_policy.get("status") != "PASS_FOR_LOCAL_TIMESTAMPING"
                    or stable_policy.get("timestamp_ingestion_allowed") is not True
                    or stable_consensus.get("status") != "CONSENSUS"
                    or not isinstance(stable_ids, list) or len(set(stable_ids)) < 2
                    or len(stable_groups) < 2 or len(stable_observations) < 2
                    or not math.isfinite(stable_uncertainty) or stable_uncertainty > 100):
                stable = False
        except (KeyError, TypeError, ValueError, OverflowError):
            stable = False
    if not stable:
        reasons.append("CLOCK_AUTHORITY_STABILITY_QUORUM_PENDING")

    uncertainty = consensus.get("uncertainty_ms")
    try:
        uncertainty_value = float(uncertainty)
    except (TypeError, ValueError, OverflowError):
        uncertainty_value = float("nan")
    if not math.isfinite(uncertainty_value) or uncertainty_value > 100.0:
        reasons.append("CLOCK_AUTHORITY_UNCERTAINTY_INVALID_OR_HIGH")

    reasons = list(dict.fromkeys(reasons))
    allowed = not reasons
    return {
        "schema": "atlas.clock-authority.ingestion-gate.v1",
        "status": "PASS_FOR_LOCAL_TIMESTAMPING" if allowed else "BLOCKED",
        "timestamp_ingestion_allowed": allowed,
        "journal_integrity": integrity,
        "journal_records_verified": records,
        "broken_sequence": result.get("broken_sequence"),
        "last_cycle_recorded_at": recorded_at,
        "cycle_age_seconds": (
            round(cycle_age_seconds, 3) if cycle_age_seconds is not None else None
        ),
        "max_cycle_age_seconds": max_age_seconds,
        "authority_policy_status": policy.get("status", "NOT_EVALUATED"),
        "authority_policy_warnings": policy.get("warnings", []),
        "windows_sync_age_seconds": policy.get("windows_sync_age_seconds"),
        "windows_root_dispersion_seconds": policy.get("windows_root_dispersion_seconds"),
        "consensus": {
            "status": consensus.get("status"),
            "accepted_sources": accepted_sources if isinstance(accepted_sources, list) else [],
            "independent_groups": declared_groups,
            "verified_independent_groups": len(independent_groups),
            "offset_ms": consensus.get("offset_ms"),
            "uncertainty_ms": uncertainty,
            "offset_mad_ms": consensus.get("offset_mad_ms"),
        },
        "reasons": reasons,
        "diagnostic_only": False,
        "pit_certified": False,
        "pit_gate_passed": False,
        "execution_authorized": False,
        "live_trading_enabled": False,
    }


async def clock_authority_ingestion_gate(request: Request) -> JSONResponse:
    """Expose the central authority's fail-closed PIT timestamp-ingestion decision."""
    denied = _clock_authority_denied(request)
    if denied:
        return denied
    result = _evaluate_clock_authority_ingestion_gate(request.app.state.data_dir)
    return JSONResponse(
        result,
        status_code=200 if result["timestamp_ingestion_allowed"] else 503,
    )


async def order_book_pit_gate(request: Request) -> JSONResponse:
    """Expose a read-only combined Clock Authority + reconstructed-book PIT gate."""
    denied = _clock_authority_denied(request)
    if denied:
        return denied
    source = request.query_params.get("source", "bybit").strip().lower()
    instrument = request.query_params.get("symbol", "BTCUSDT").strip().upper()
    if source != "bybit":
        return JSONResponse(
            {
                "schema": "atlas.order-book.pit-gate.v1",
                "state": "BLOCKED",
                "pit_eligible": False,
                "reasons": ["only Bybit linear order-book stream is implemented in this gate"],
                "execution_authorized": False,
                "order_submission_enabled": False,
            },
            status_code=422,
        )
    if not instrument.isalnum() or not 3 <= len(instrument) <= 32:
        return JSONResponse(
            {"error": "symbol must be an alphanumeric instrument identifier"},
            status_code=422,
        )
    try:
        max_age_seconds = float(request.query_params.get("max_age_seconds", "2"))
    except (TypeError, ValueError, OverflowError):
        return JSONResponse({"error": "max_age_seconds must be numeric"}, status_code=422)
    if not math.isfinite(max_age_seconds) or not 0.1 <= max_age_seconds <= 10:
        return JSONResponse(
            {"error": "max_age_seconds must be between 0.1 and 10"},
            status_code=422,
        )
    from atlas.market_data.order_book_gate import evaluate_order_book_pit_gate

    clock_gate = _evaluate_clock_authority_ingestion_gate(request.app.state.data_dir)
    journal_path = Path(
        os.getenv(
            "ATLAS_ORDER_BOOK_DB",
            str(request.app.state.data_dir / "order_book.sqlite3"),
        )
    )
    result = evaluate_order_book_pit_gate(
        journal_path,
        source=source,
        instrument=instrument,
        clock_authority_gate=clock_gate,
        max_event_age_seconds=max_age_seconds,
    )
    payload = {
        "schema": "atlas.order-book.pit-gate.v1",
        **result.to_dict(),
        "clock_authority_gate": clock_gate,
        "data_scope": "ORDER_BOOK_ONLY",
        "execution_authorized": False,
        "order_submission_enabled": False,
        "live_trading_enabled": False,
    }
    return JSONResponse(payload, status_code=200 if result.pit_eligible else 503)


async def federation_health(request: Request) -> JSONResponse:
    denied = _deny(request)
    if denied:
        return denied
    return JSONResponse(platform_health())


async def safety(request: Request) -> JSONResponse:
    denied = _deny(request)
    if denied:
        return denied
    return JSONResponse(
        {
            "dry_run": settings.dry_run,
            "live_trading_enabled": settings.live_trading_enabled,
            "execution_authorized": False,
            "order_routes_available": False,
            "wallet_access": False,
            "market_data_provider": settings.market_data_provider,
            "futures_market_data_provider": settings.futures_market_data_provider,
        }
    )


async def nobitex_account_status(request: Request) -> JSONResponse:
    """Expose configuration/readiness only; never reads account data or makes a private request."""
    denied = _deny(request)
    if denied:
        return denied
    api_key_present = bool(os.getenv("NOBITEX_API_KEY", "").strip())
    private_key_present = bool(os.getenv("NOBITEX_API_PRIVATE_KEY", "").strip())
    credentials_configured = api_key_present and private_key_present
    return JSONResponse(
        {
            "provider": "nobitex",
            "account_scope": "MARGIN",
            "adapter_implemented": True,
            "credentials_configured": credentials_configured,
            "runtime_state": (
                "CREDENTIALS_CONFIGURED_PROBE_REQUIRED"
                if credentials_configured
                else "CREDENTIALS_MISSING"
            ),
            "private_api_probe": "NOT_PERFORMED",
            "account_snapshot": "NOT_AVAILABLE",
            "snapshot_consistency": "NON_ATOMIC_READ",
            "futures_risk_certified": False,
            "execution_authorized": False,
            "order_routes_available": False,
        }
    )


async def agents(request: Request) -> JSONResponse:
    denied = _deny(request)
    if denied:
        return denied
    return JSONResponse(
        {
            "agents": [
                {
                    "agent_id": name,
                    "weight": weight,
                    "state": "IDLE",
                    "execution_mode": "READ_ONLY_RESEARCH",
                }
                for name, weight in WEIGHTS.items()
            ],
            "count": len(WEIGHTS),
        }
    )


async def bots(request: Request) -> JSONResponse:
    denied = _deny(request)
    if denied:
        return denied
    from atlas.agents.bot_registry import BotRegistry

    registry = BotRegistry(request.app.state.data_dir / "bot_registry.json")
    profiles = registry.all()
    return JSONResponse(
        {"bots": [_jsonable_profile(item) for item in profiles], "count": len(profiles)}
    )


async def futures_universe_catalog(request: Request) -> JSONResponse:
    """Expose Atlas-owned live OKX linear-swap universe; read-only and diagnostic."""
    denied = _deny(request)
    if denied:
        return denied
    from datetime import UTC, datetime

    from atlas.market_data.okx import OKXMarketDataError, OKXMarketDataProvider

    try:
        symbols = OKXMarketDataProvider().fetch_available_symbols()
    except (OKXMarketDataError, OSError, TimeoutError, ValueError) as exc:
        status_code, error_code = _market_data_error_status(exc)
        return JSONResponse(
            {
                "schema": "atlas.futures-universe-catalog.v1",
                "status": "UNAVAILABLE",
                "error_code": error_code,
                "detail": " ".join(str(exc).split())[:240],
                "execution_authorized": False,
                "order_submission_enabled": False,
            },
            status_code=status_code,
        )
    instruments = [
        {
            "provider": "okx",
            "instrument_id": f"{symbol[:-4]}-USDT-SWAP",
            "provider_symbol": symbol,
            "market_kind": "LINEAR_USDT_PERPETUAL",
            "settle_currency": "USDT",
            "enabled": True,
        }
        for symbol in sorted(set(symbols))
    ]
    canonical = json.dumps(
        instruments, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    registry_version = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return JSONResponse(
        {
            "schema": "atlas.futures-universe-catalog.v1",
            "provider": "okx",
            "observed_at": datetime.now(UTC).isoformat(),
            "registry_version": registry_version,
            "instrument_count": len(instruments),
            "instruments": instruments,
            "supported_timeframes": ["1m"],
            "required_fields": [
                "candles",
                "mark_price",
                "index_price",
                "funding_rate",
                "open_interest",
            ],
            "diagnostic_only": True,
            "risk_authorized": False,
            "execution_authorized": False,
            "order_submission_enabled": False,
        }
    )


def _market_data_partition_paths(data_dir: Path, primary_path: Path) -> tuple[Path, ...]:
    """Resolve the manifest-backed logical store without mutating any partition."""
    primary = primary_path.resolve()
    manifest_path = data_dir / "atlas_market_data_partition_manifest.json"
    if not manifest_path.is_file():
        return (primary,)

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        if not isinstance(manifest, dict) or manifest.get("schema") != "atlas_market_data_partition_manifest_v1":
            raise ValueError("unsupported_partition_manifest_schema")
        entries = manifest.get("partitions")
        if not isinstance(entries, list) or not entries:
            raise ValueError("partition_manifest_has_no_partitions")

        primary_key = os.path.normcase(str(primary))
        primary_seen = False
        seen: set[str] = set()
        archives: list[Path] = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("invalid_partition_entry")
            raw_path = entry.get("path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                raise ValueError("partition_path_missing")
            candidate = Path(raw_path)
            if not candidate.is_absolute():
                candidate = data_dir / candidate
            candidate = candidate.resolve()
            key = os.path.normcase(str(candidate))
            if key in seen:
                raise ValueError("duplicate_partition_path")
            seen.add(key)
            if not candidate.is_file():
                raise FileNotFoundError(f"partition_file_missing:{candidate.name}")

            is_read_only_archive = entry.get("read_only_archive") is True
            if key == primary_key:
                if is_read_only_archive:
                    raise ValueError("primary_partition_marked_archive")
                primary_seen = True
            else:
                if not is_read_only_archive:
                    raise ValueError("non_primary_partition_must_be_read_only")
                archives.append(candidate)

        if not primary_seen:
            raise ValueError("primary_partition_not_in_manifest")
        return (primary, *archives)
    except (OSError, TypeError, ValueError, KeyError) as exc:
        raise ValueError(f"invalid_market_data_partition_manifest:{type(exc).__name__}") from exc


def _attach_market_data_partitions(db: sqlite3.Connection, paths: tuple[Path, ...]) -> tuple[str, ...]:
    """Attach every archive read-only and verify schema parity before querying."""
    tables = {row[0] for row in db.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
    if "market_events" not in tables:
        raise sqlite3.DatabaseError("primary_market_events_table_missing")
    primary_columns = tuple(row[1] for row in db.execute("PRAGMA main.table_info(market_events)"))
    if not primary_columns:
        raise sqlite3.DatabaseError("primary_market_events_schema_missing")

    schemas = ["main"]
    for index, path in enumerate(paths[1:], start=1):
        alias = f"partition_{index}"
        db.execute(f"ATTACH DATABASE ? AS {alias}", (path.as_uri() + "?mode=ro",))
        tables = {
            row[0]
            for row in db.execute(f"SELECT name FROM {alias}.sqlite_master WHERE type='table'")
        }
        columns = tuple(row[1] for row in db.execute(f"PRAGMA {alias}.table_info(market_events)"))
        if "market_events" not in tables or columns != primary_columns:
            raise sqlite3.DatabaseError(f"partition_schema_mismatch:{alias}")
        schemas.append(alias)

    db.execute("PRAGMA query_only=ON")
    return tuple(schemas)


def _pit_event_rejection_reasons(item: dict[str, Any]) -> list[str]:
    """Fail closed on missing lineage, backfills, or invalid timestamp ordering."""
    reasons: list[str] = []
    if item.get("is_backfill"):
        reasons.append("BACKFILL_EVENT")
    if not isinstance(item.get("source"), str) or not item["source"].strip():
        reasons.append("SOURCE_MISSING")

    raw_hash = item.get("raw_payload_hash")
    if (
        not isinstance(raw_hash, str)
        or len(raw_hash) != 64
        or any(char not in "0123456789abcdef" for char in raw_hash.lower())
    ):
        reasons.append("RAW_PAYLOAD_HASH_MISSING_OR_INVALID")
    clock_evidence_id = item.get("clock_authority_evidence_id")
    if not isinstance(clock_evidence_id, str) or not clock_evidence_id.strip():
        reasons.append("CLOCK_AUTHORITY_EVIDENCE_ID_MISSING")

    parsed: dict[str, datetime] = {}
    for field in ("observed_at", "available_at", "received_at", "inserted_at"):
        raw = item.get(field)
        if not isinstance(raw, str) or not raw.strip():
            reasons.append(f"{field.upper()}_MISSING_OR_INVALID")
            continue
        try:
            value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            reasons.append(f"{field.upper()}_MISSING_OR_INVALID")
            continue
        if value.tzinfo is None or value.utcoffset() is None:
            reasons.append(f"{field.upper()}_TIMEZONE_UNKNOWN")
            continue
        parsed[field] = value.astimezone(UTC)

    if len(parsed) == 4:
        if parsed["observed_at"] > parsed["available_at"]:
            reasons.append("OBSERVED_AFTER_AVAILABLE")
        if parsed["available_at"] > parsed["received_at"]:
            reasons.append("AVAILABLE_AFTER_RECEIVED")
        if parsed["received_at"] < parsed["observed_at"]:
            reasons.append("RECEIVED_BEFORE_OBSERVED")
        if parsed["inserted_at"] < parsed["received_at"]:
            reasons.append("INSERTED_BEFORE_RECEIVED")

    if item.get("kind") == "ORDERBOOK" and not item.get("snapshot_id"):
        reasons.append("ORDERBOOK_SNAPSHOT_ID_MISSING")
    return reasons


async def market_data_events(request: Request) -> JSONResponse:
    """Read bounded, append-only Atlas market events; never writes or authorizes risk."""
    denied = _market_data_read_denied(request)
    if denied:
        return denied

    symbol = request.query_params.get("symbol", "BTCUSDT").strip().upper()
    canonical = symbol.replace("_", "").replace("-", "")
    if canonical not in ACTIVE_FUTURES_SYMBOLS:
        return JSONResponse(
            {"error": "symbol is outside the active Atlas research universe",
             "error_code": "SYMBOL_OUT_OF_SCOPE", "supported_symbols": sorted(ACTIVE_FUTURES_SYMBOLS)},
            status_code=422,
        )

    market_type = request.query_params.get("market_type", "PERPETUAL").strip().upper()
    if market_type not in {"PERPETUAL", "MARGIN"}:
        return JSONResponse({"error": "market_type must be PERPETUAL or MARGIN"}, status_code=422)
    allowed_venues = set(PERPETUAL_SYMBOL_BY_VENUE[canonical]) if market_type == "PERPETUAL" else {"nobitex"}
    venue = request.query_params.get("venue", "").strip().lower()
    if venue and venue not in allowed_venues:
        return JSONResponse(
            {"error": "venue is not enabled for the requested market_type",
             "supported_venues": sorted(allowed_venues)}, status_code=422
        )

    kind = request.query_params.get("kind", "").strip().upper()
    allowed_kinds = {"CANDLE", "TICKER", "ORDERBOOK", "TRADE", "TRADE_AGGREGATE"}
    if market_type == "MARGIN":
        allowed_kinds = {"INSTRUMENT", "ORDERBOOK", "TRADE"}
    if kind and kind not in allowed_kinds:
        return JSONResponse({"error": "unsupported event kind", "supported_kinds": sorted(allowed_kinds)}, status_code=422)

    try:
        limit = int(request.query_params.get("limit", "100"))
    except ValueError:
        return JSONResponse({"error": "limit must be an integer between 1 and 500"}, status_code=422)
    if not 1 <= limit <= 500:
        return JSONResponse({"error": "limit must be an integer between 1 and 500"}, status_code=422)

    available_from = request.query_params.get("available_from", "").strip()
    if available_from:
        try:
            parsed = datetime.fromisoformat(available_from.replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError
            available_from = parsed.astimezone(UTC).isoformat()
        except ValueError:
            return JSONResponse({"error": "available_from must be timezone-aware ISO-8601"}, status_code=422)

    db_path = request.app.state.data_dir / "atlas_market_data.sqlite3"
    manifest_path = request.app.state.data_dir / "atlas_market_data_partition_manifest.json"
    if not db_path.is_file():
        if manifest_path.is_file():
            return JSONResponse({
                "schema": "atlas.market-events.read.v1", "status": "UNAVAILABLE",
                "error_code": "PARTITIONED_STORE_PRIMARY_MISSING",
                "risk_authorized": False, "execution_authorized": False,
            }, status_code=503)
        return JSONResponse(
            {"schema": "atlas.market-events.read.v1", "status": "NOT_INITIALIZED",
             "events": [], "count": 0, "total_matching": 0,
             "risk_authorized": False, "execution_authorized": False}, status_code=503
        )

    venue_symbols = (
        PERPETUAL_SYMBOL_BY_VENUE[canonical]
        if market_type == "PERPETUAL"
        else {"nobitex": canonical}
    )
    venue_values = sorted(venue_symbols)
    venue_symbol_filter = " OR ".join(
        "(e.venue=? AND e.symbol=?)" for _ in venue_values
    )
    clauses = [
        "e.market_type=?",
        "(" + venue_symbol_filter + ")",
        "e.kind IN (" + ",".join("?" for _ in (kind,) if kind) + ")" if kind else "1=1",
    ]
    params: list[Any] = [
        market_type,
        *[value for venue_name in venue_values for value in (venue_name, venue_symbols[venue_name])],
    ]
    if kind:
        params.append(kind)
    if available_from:
        clauses.append("e.available_at >= ?")
        params.append(available_from)
    if venue:
        clauses.append("e.venue=?")
        params.append(venue)
    where = " AND ".join(clauses)
    partition_count = 1

    try:
        partition_paths = _market_data_partition_paths(request.app.state.data_dir, db_path)
        partition_count = len(partition_paths)
        uri = db_path.resolve().as_uri() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            schemas = _attach_market_data_partitions(db, partition_paths)
            selected_columns = (
                "event_id,venue,symbol,market_type,kind,exchange_ts_ms,received_at,available_at,"
                "observed_at,source,payload_json,schema_version,sequence,snapshot_id,is_backfill,"
                "raw_payload_hash,clock_authority_evidence_id,inserted_at"
            )
            branches: list[str] = []
            query_params: list[Any] = []
            for index, schema in enumerate(schemas):
                exclusions = [
                    f"NOT EXISTS (SELECT 1 FROM {previous}.market_events prior "
                    "WHERE prior.event_id=e.event_id)"
                    for previous in schemas[:index]
                ]
                if index:
                    for previous in schemas[:index]:
                        conflict = db.execute(
                            f"""SELECT 1 FROM {schema}.market_events e
                                JOIN {previous}.market_events prior ON prior.event_id=e.event_id
                                WHERE {where} AND (
                                    prior.venue<>e.venue OR prior.symbol<>e.symbol
                                    OR prior.market_type<>e.market_type OR prior.kind<>e.kind
                                    OR prior.payload_json<>e.payload_json
                                    OR prior.raw_payload_hash IS NOT e.raw_payload_hash
                                    OR prior.clock_authority_evidence_id IS NOT e.clock_authority_evidence_id
                                ) LIMIT 1""",
                            params,
                        ).fetchone()
                        if conflict:
                            raise sqlite3.DatabaseError("partition_event_id_conflict")
                exclusion_sql = " AND " + " AND ".join(exclusions) if exclusions else ""
                branches.append(
                    f"SELECT {selected_columns} FROM {schema}.market_events e "
                    f"WHERE {where}{exclusion_sql}"
                )
                query_params.extend(params)

            combined = " UNION ALL ".join(branches)
            total = db.execute(
                f"SELECT COUNT(*) FROM ({combined})", query_params
            ).fetchone()[0]
            rows = db.execute(
                f"""SELECT * FROM ({combined})
                    ORDER BY COALESCE(available_at,received_at) DESC, received_at DESC
                    LIMIT ?""",
                [*query_params, limit],
            ).fetchall()
        finally:
            db.close()
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        return JSONResponse({
            "schema": "atlas.market-events.read.v1", "status": "UNAVAILABLE",
            "error_code": "PARTITIONED_STORE_READ_FAILED",
            "detail": " ".join(str(exc).split())[:160],
            "risk_authorized": False, "execution_authorized": False,
        }, status_code=503)

    events = []
    try:
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json"))
            item["is_backfill"] = bool(item["is_backfill"])
            item["pit_rejection_reasons"] = _pit_event_rejection_reasons(item)
            item["pit_candidate"] = not item["pit_rejection_reasons"]
            events.append(item)
    except (TypeError, json.JSONDecodeError):
        return JSONResponse({"schema": "atlas.market-events.read.v1", "status": "DEGRADED",
                             "error_code": "INVALID_STORED_EVENT_PAYLOAD",
                             "risk_authorized": False, "execution_authorized": False}, status_code=503)

    clock_gate = _evaluate_clock_authority_ingestion_gate(request.app.state.data_dir)
    return JSONResponse({
        "schema": "atlas.market-events.read.v1", "status": "OK" if events else "NO_DATA",
        "symbol": canonical, "market_type": market_type,
        "venues": sorted({event["venue"] for event in events}),
        "kind": kind or "ALL_SUPPORTED", "count": len(events), "total_matching": total,
        "limit": limit, "available_from": available_from or None, "events": events,
        "data_store_mode": "PARTITIONED_READ_ONLY" if partition_count > 1 else "SINGLE_FILE",
        "partition_count": partition_count,
        "pit_status": "CANDIDATES_REQUIRE_GAP_AND_LINEAGE_VALIDATION",
        "clock_gate": clock_gate,
        "risk_evidence_complete": False, "risk_authorized": False,
        "execution_authorized": False, "order_submission_enabled": False,
    })

async def collect_apex_snapshot(request: Request) -> JSONResponse:
    """Collect a source-provenance OKX snapshot for APEX; never analyze or trade."""
    denied = _deny(request)
    if denied:
        return denied
    provider = request.query_params.get("provider", "okx").strip().lower()
    if provider != "okx":
        return JSONResponse(
            {
                "error": "requested futures provider is not enabled for PIT export",
                "error_code": "PROVIDER_NOT_PIT_CERTIFIED",
                "requested_provider": provider,
                "supported_providers": ["okx"],
                "provider_readiness": {"bybit": "PIT_NOT_CERTIFIED"},
            },
            status_code=422,
        )
    gate = await clock_authority_ingestion_gate(request)
    if gate.status_code != 200:
        return JSONResponse(
            {"error": "central Clock Authority blocked PIT export",
             "error_code": "CLOCK_AUTHORITY_INGESTION_GATE_BLOCKED",
             "clock_authority_gate": json.loads(gate.body.decode("utf-8")),
             "execution_authorized": False,
             "order_routes_available": False},
            status_code=503,
        )
    symbol = request.query_params.get("symbol", "BTCUSDT")
    timeframe = request.query_params.get("timeframe", "1m")
    try:
        limit = int(request.query_params.get("limit", "200"))
    except ValueError:
        return JSONResponse({"error": "limit must be an integer"}, status_code=422)
    metadata_value = request.query_params.get("operational_metadata")
    if metadata_value is not None:
        metadata_value = metadata_value.strip().lower()
        if metadata_value not in {"true", "false"}:
            return JSONResponse(
                {"error": "operational_metadata must be true or false"}, status_code=422
            )
    bulk_context_value = request.query_params.get("bulk_context", "false").strip().lower()
    if bulk_context_value not in {"true", "false"}:
        return JSONResponse({"error": "bulk_context must be true or false"}, status_code=422)
    try:
        from atlas.market_data.okx import OKXMarketDataError
        from atlas.market_data.okx_snapshot import OKXSnapshotAssembler

        assembler = OKXSnapshotAssembler()
        include_metadata = True if metadata_value is None else metadata_value == "true"
        if bulk_context_value == "true":
            def fetch_with_bulk_context():
                context = _cached_okx_bulk_context(assembler)
                return assembler.fetch(
                    symbol,
                    timeframe,
                    limit,
                    include_operational_metadata=include_metadata,
                    bulk_context=context,
                )
            fetch_call = fetch_with_bulk_context
        elif metadata_value is None:
            fetch_call = partial(assembler.fetch, symbol, timeframe, limit)
        else:
            fetch_call = partial(
                assembler.fetch,
                symbol,
                timeframe,
                limit,
                include_operational_metadata=include_metadata,
            )
        exported = await asyncio.get_running_loop().run_in_executor(
            _APEX_EXPORT_EXECUTOR, fetch_call
        )
    except (ValueError, TypeError, OKXMarketDataError, OSError, TimeoutError) as exc:
        status_code, error_code = _market_data_error_status(exc)
        detail = " ".join(str(exc).split())[:240]
        return JSONResponse(
            {"error": detail, "error_code": error_code},
            status_code=status_code,
        )
    return JSONResponse(
        {
            "schema_version": "atlas.evidence-export.v1",
            "snapshot_id": exported.snapshot_id,
            "content_hash": exported.content_hash,
            "provider": exported.provider,
            "symbol": exported.symbol,
            "timeframe": exported.timeframe,
            "as_of": exported.as_of.isoformat(),
            "canonical_json": exported.canonical_json,
            "execution_mode": "READ_ONLY_RESEARCH",
            "execution_authorized": False,
            "order_routes_available": False,
        }
    )


async def analyze_apex_snapshot_route(request: Request) -> JSONResponse:
    denied = _deny(request)
    if denied:
        return denied
    raw = await request.body()
    if len(raw) > 12_000_000:
        return JSONResponse({"error": "snapshot payload exceeds size limit"}, status_code=413)
    try:
        envelope = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse({"error": "request body must be valid JSON"}, status_code=400)
    if not isinstance(envelope, dict):
        return JSONResponse({"error": "snapshot envelope must be a JSON object"}, status_code=422)
    try:
        from atlas.integrations.apex_snapshot import (
            analyze_apex_snapshot,
            build_engine_submission,
            consume_apex_snapshot,
        )

        shared_snapshot = consume_apex_snapshot(envelope)
        gate = await clock_authority_ingestion_gate(request)
        if gate.status_code != 200:
            return JSONResponse(
                {
                    "error": "central Clock Authority blocked snapshot analysis",
                    "error_code": "CLOCK_AUTHORITY_INGESTION_GATE_BLOCKED",
                    "clock_authority_gate": json.loads(gate.body.decode("utf-8")),
                    "execution_authorized": False,
                    "order_routes_available": False,
                },
                status_code=503,
            )
        scan = analyze_apex_snapshot(envelope)
        submission = build_engine_submission(shared_snapshot, scan)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    payload_json = envelope.get("payload_json")
    if not isinstance(payload_json, str):
        return JSONResponse({"error": "snapshot payload_json is missing"}, status_code=422)
    content_hash = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
    final = scan.final_decision
    consensus = scan.consensus
    return JSONResponse(
        {
            "snapshot_id": envelope["snapshot_id"],
            "snapshot_content_hash": content_hash,
            "submission": submission,
            "symbol": scan.symbol,
            "timeframe": scan.timeframe,
            "provider": scan.source,
            "latest_price": scan.latest_price,
            "latest_timestamp": scan.latest_timestamp.isoformat(),
            "data_quality": {
                "allowed": scan.data_quality.allowed,
                "reasons": list(scan.data_quality.reasons),
            },
            "specialists": [
                {
                    "agent_id": item.agent,
                    "side": item.side.value,
                    "score": item.score,
                    "eligible": item.eligible,
                    "veto": item.veto,
                    "reasons": list(item.reasons),
                }
                for item in scan.agent_results
            ],
            "consensus": {
                "side": consensus.side.value,
                "score": consensus.score,
                "eligible": consensus.eligible,
                "veto": consensus.veto,
                "reasons": list(consensus.reasons),
            },
            "final_adjudication": {
                "side": final.side,
                "confidence": final.confidence,
                "status": final.status,
                "evidence_for": list(final.evidence_for),
                "evidence_against": list(final.evidence_against),
                "reasoning": list(final.reasoning),
            },
            "audit": {
                "run_id": scan.audit.run_id if scan.audit else None,
                "engine_version": scan.audit.engine_version if scan.audit else None,
                "input_sha256": scan.audit.input_sha256 if scan.audit else None,
                "output_sha256": scan.audit.output_sha256 if scan.audit else None,
            },
            "decision_history_id": scan.decision_history_id,
            "execution_mode": "READ_ONLY_RESEARCH",
            "execution_authorized": False,
            "order_routes_available": False,
        }
    )


async def replay_events(request: Request) -> JSONResponse:
    denied = _deny(request)
    if denied:
        return denied
    from atlas.backtesting.replay_events import ReplayEventStore

    path = request.app.state.data_dir / "replay_events.sqlite3"
    if not path.exists():
        return JSONResponse({"events": [], "count": 0, "integrity": "NOT_INITIALIZED"})
    store = ReplayEventStore(path)
    try:
        valid, count, broken = store.verify()
        rows = store.list_events(limit=500)
        return JSONResponse(
            {
                "events": rows,
                "count": count,
                "integrity": "VALID" if valid else "BROKEN",
                "broken_sequence": broken,
            }
        )
    finally:
        store.close()


def create_app(*, api_token: str | None = None, data_dir: str | Path | None = None) -> Starlette:
    root = Path(data_dir) if data_dir is not None else Path("runtime")
    root.mkdir(parents=True, exist_ok=True)
    app = Starlette(
        routes=[
            Route("/api/v1/health", health, methods=["GET"]),
            Route("/api/v1/market-data/context", market_context, methods=["GET"]),
            Route("/api/v1/market-data/clock-health", clock_health, methods=["GET"]),
            Route("/api/v1/market-data/clock-health/https", https_clock_health, methods=["GET"]),
            Route("/api/v1/market-data/clock-health/history", clock_health_history, methods=["GET"]),
            Route("/api/v1/market-data/clock-health/summary", clock_drift_summary, methods=["GET"]),
            Route("/api/v1/market-data/clock-health/gate", local_time_health_gate, methods=["GET"]),
            Route("/api/v1/market-data/clock-authority", clock_authority_status, methods=["GET"]),
            Route(
                "/api/v1/market-data/clock-authority/ingestion-gate",
                clock_authority_ingestion_gate,
                methods=["GET"],
            ),
            Route(
                "/api/v1/market-data/order-book/pit-gate",
                order_book_pit_gate,
                methods=["GET"],
            ),
            Route("/api/v1/platform/health", federation_health, methods=["GET"]),
            Route("/api/v1/system/safety", safety, methods=["GET"]),
            Route("/api/v1/account/nobitex/status", nobitex_account_status, methods=["GET"]),
            Route("/api/v1/agents", agents, methods=["GET"]),
            Route("/api/v1/fleet/bots", bots, methods=["GET"]),
            Route("/api/v1/replay/events", replay_events, methods=["GET"]),
            Route("/api/v1/market-data/futures-universe", futures_universe_catalog, methods=["GET"]),
            Route("/api/v1/market-data/events", market_data_events, methods=["GET"]),
            Route("/api/v1/market-data/ohlcv", market_data_ohlcv, methods=["GET"]),
            Route("/api/v1/research/apex-snapshot/collect", collect_apex_snapshot, methods=["GET"]),
            Route(
                "/api/v1/research/apex-snapshot/analyze",
                analyze_apex_snapshot_route,
                methods=["POST"],
            ),
        ]
    )
    app.state.api_token = api_token if api_token is not None else os.getenv("ATLAS_API_TOKEN", "")
    app.state.data_dir = root
    return app


def resolve_server_config() -> dict[str, Any]:
    host = os.getenv("ATLAS_API_BIND_HOST", "127.0.0.1").strip()
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError(
            "ATLAS_API_BIND_HOST must be a literal loopback or private IPv4 address"
        ) from exc
    rfc1918 = (
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"),
    )
    allowed_private = any(address in network for network in rfc1918)
    if (
        address.version != 4
        or address.is_unspecified
        or address.is_link_local
        or address.is_multicast
        or not (address.is_loopback or allowed_private)
    ):
        raise ValueError("API may bind only to loopback or a specific RFC1918 private IPv4 address")
    port = int(os.getenv("ATLAS_API_PORT", "8766"))
    if not 1024 <= port <= 65535:
        raise ValueError("ATLAS_API_PORT must be between 1024 and 65535")
    config: dict[str, Any] = {"host": str(address), "port": port}
    if not address.is_loopback:
        token = os.getenv("ATLAS_API_TOKEN", "")
        cert = os.getenv("ATLAS_API_TLS_CERT", "")
        key = os.getenv("ATLAS_API_TLS_KEY", "")
        if len(token) < 32:
            raise ValueError(
                "Private-network API binding requires ATLAS_API_TOKEN of at least 32 characters"
            )
        if not cert or not key or not Path(cert).is_file() or not Path(key).is_file():
            raise ValueError(
                "Private-network API binding requires existing TLS certificate and key files"
            )
        config.update(ssl_certfile=cert, ssl_keyfile=key)
    return config


def main() -> None:
    import uvicorn

    uvicorn.run("atlas.api.app:app", **resolve_server_config(), log_level="info")


app = create_app()

if __name__ == "__main__":
    main()
