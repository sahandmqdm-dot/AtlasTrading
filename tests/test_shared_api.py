from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

from atlas.api.app import create_app, resolve_server_config


def request(
    app: Any,
    path: str,
    headers: dict[str, str] | None = None,
    *,
    method: str = "GET",
    body: bytes = b"",
) -> tuple[int, dict[str, Any]]:
    async def run() -> tuple[int, dict[str, Any]]:
        sent: list[dict[str, Any]] = []
        parsed_path = urlsplit(path)
        raw_headers = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": parsed_path.path,
            "raw_path": parsed_path.path.encode(),
            "query_string": parsed_path.query.encode(),
            "headers": raw_headers,
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8766),
        }

        body_sent = False

        async def receive() -> dict[str, Any]:
            nonlocal body_sent
            if body_sent:
                return {"type": "http.request", "body": b"", "more_body": False}
            body_sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        await app(scope, receive, send)
        status = next(item["status"] for item in sent if item["type"] == "http.response.start")
        response_body = b"".join(
            item.get("body", b"") for item in sent if item["type"] == "http.response.body"
        )
        return status, json.loads(response_body or b"{}")

    return asyncio.run(run())


def post_json(
    app: Any,
    path: str,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    async def run() -> tuple[int, dict[str, Any]]:
        sent: list[dict[str, Any]] = []
        raw_body = json.dumps(payload).encode()
        raw_headers = [
            (key.lower().encode(), value.encode()) for key, value in (headers or {}).items()
        ]
        raw_headers.append((b"content-type", b"application/json"))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": raw_headers,
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8766),
        }

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": raw_body, "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        await app(scope, receive, send)
        status = next(item["status"] for item in sent if item["type"] == "http.response.start")
        body = b"".join(
            item.get("body", b"") for item in sent if item["type"] == "http.response.body"
        )
        return status, json.loads(body or b"{}")

    return asyncio.run(run())


def test_health_is_minimal_and_never_advertises_live_execution(tmp_path: Path) -> None:
    status, payload = request(create_app(data_dir=tmp_path), "/api/v1/health")
    assert status == 200
    assert payload["status"] == "online"
    assert payload["api_version"] == "1"
    assert payload["api_capabilities"] == [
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
    ]
    assert payload["dry_run"] is True
    assert payload["live_trading_enabled"] is False


def test_market_context_route_separates_futures_and_spot_capabilities(tmp_path: Path):
    app = create_app(data_dir=tmp_path)
    status, futures = request(
        app, "/api/v1/market-data/context?mode=futures_usdt&symbol=BTCUSDT"
    )
    assert status == 200
    assert futures["schema"] == "atlas.market-context.v1"
    assert futures["market_type"] == "linear_perpetual"
    assert futures["capabilities"]["mark_price"] is True
    assert futures["capabilities"]["derivatives_risk"] is True
    assert futures["execution_authorized"] is False
    assert futures["order_routes_available"] is False

    status, spot = request(
        app, "/api/v1/market-data/context?mode=spot_irt&symbol=BTCIRT"
    )
    assert status == 200
    assert spot["market_type"] == "spot"
    assert spot["provider_routes"]["spot_ohlcv"] == ["nobitex"]
    assert spot["provider_routes"]["spot_ticker"] == ["nobitex"]
    assert spot["provider_routes"]["spot_market_pairs_snapshot"] == ["ramzinex"]
    assert spot["capabilities"]["derivatives_risk"] is False


def test_market_context_route_rejects_invalid_mode_symbol_pairs(tmp_path: Path):
    app = create_app(data_dir=tmp_path)
    status, payload = request(
        app, "/api/v1/market-data/context?mode=spot_irt&symbol=BTCUSDT"
    )
    assert status == 422
    assert payload["error_code"] == "INVALID_MARKET_CONTEXT"
    assert payload["execution_authorized"] is False


def test_market_context_route_requires_api_token_when_configured(tmp_path: Path):
    token = "m" * 40
    app = create_app(api_token=token, data_dir=tmp_path)
    assert request(
        app, "/api/v1/market-data/context?mode=futures_usdt&symbol=BTCUSDT"
    )[0] == 401
    status, payload = request(
        app,
        "/api/v1/market-data/context?mode=futures_usdt&symbol=BTCUSDT",
        {"Authorization": f"Bearer {token}"},
    )
    assert status == 200
    assert payload["execution_authorized"] is False


def test_protected_routes_require_bearer_token(tmp_path: Path) -> None:
    app = create_app(api_token="x" * 40, data_dir=tmp_path)
    assert request(app, "/api/v1/agents")[0] == 401
    status, payload = request(app, "/api/v1/agents", {"Authorization": "Bearer " + "x" * 40})
    assert status == 200
    assert payload["count"] == 15


def test_bot_registry_endpoint_is_read_only_and_empty_by_default(tmp_path: Path) -> None:
    status, payload = request(create_app(data_dir=tmp_path), "/api/v1/fleet/bots")
    assert status == 200
    assert payload == {"bots": [], "count": 0}


def test_replay_endpoint_does_not_create_database_on_read(tmp_path: Path) -> None:
    status, payload = request(create_app(data_dir=tmp_path), "/api/v1/replay/events")
    assert status == 200
    assert payload["integrity"] == "NOT_INITIALIZED"
    assert not (tmp_path / "replay_events.sqlite3").exists()


def test_clock_health_history_is_read_only_when_uninitialized(tmp_path: Path):
    app = create_app(data_dir=tmp_path)
    status, payload = request(app, "/api/v1/market-data/clock-health/history")
    assert status == 200
    assert payload["integrity"] == "NOT_INITIALIZED"
    assert payload["samples"] == []
    assert not (tmp_path / "clock_health.sqlite3").exists()


def test_clock_health_history_verifies_and_returns_persisted_samples(tmp_path: Path):
    from atlas.market_data.clock_health_store import ClockHealthSample, ClockHealthStore

    database = tmp_path / "clock_health.sqlite3"
    store = ClockHealthStore(database)
    store.append(
        ClockHealthSample(
            provider="okx",
            status="MEASURED",
            provider_time="2026-12-15T00:00:00+00:00",
            local_midpoint="2026-12-15T00:00:00+00:00",
            offset_ms="1.000",
            round_trip_ms="10.000",
            uncertainty_ms="5.000",
            recorded_at="2026-12-15T00:00:01+00:00",
        )
    )
    store.close()
    status, payload = request(
        create_app(data_dir=tmp_path), "/api/v1/market-data/clock-health/history?limit=1"
    )
    assert status == 200
    assert payload["integrity"] == "VALID"
    assert payload["count"] == 1
    assert payload["returned"] == 1
    assert payload["samples"][0]["offset_ms"] == "1.000"
    assert payload["pit_certified"] is False
    assert payload["execution_authorized"] is False


def test_clock_health_history_rejects_invalid_limit(tmp_path: Path):
    status, payload = request(
        create_app(data_dir=tmp_path), "/api/v1/market-data/clock-health/history?limit=0"
    )
    assert status == 422
    assert "limit" in payload["error"]


def test_clock_health_is_protected_and_explicitly_non_certifying(monkeypatch, tmp_path: Path):
    from atlas.market_data import okx

    called = []
    measurement = {
        "provider": "okx",
        "status": "MEASURED",
        "provider_time": "2026-12-15T00:00:00+00:00",
        "local_midpoint": "2026-12-15T00:00:00+00:00",
        "offset_ms": "2.500",
        "round_trip_ms": "20.000",
        "uncertainty_ms": "10.000",
    }
    monkeypatch.setattr(
        okx.OKXMarketDataProvider,
        "clock_health",
        lambda self: (called.append(True) or measurement),
    )
    token = "k" * 40
    app = create_app(api_token=token, data_dir=tmp_path)

    denied_status, denied_payload = request(app, "/api/v1/market-data/clock-health")
    assert denied_status == 401
    assert denied_payload["error"] == "unauthorized"
    assert called == []

    status, payload = request(
        app,
        "/api/v1/market-data/clock-health",
        {"Authorization": f"Bearer {token}"},
    )
    assert status == 200
    assert payload["status"] == "MEASURED"
    assert payload["offset_ms"] == "2.500"
    assert payload["uncertainty_ms"] == "10.000"
    assert payload["diagnostic_only"] is True
    assert payload["pit_certified"] is False
    assert payload["pit_gate_passed"] is False
    assert payload["execution_authorized"] is False
    assert payload["evidence_persisted"] is True
    assert payload["evidence_inserted"] is True
    assert payload["journal_integrity"] == "VALID"
    assert payload["journal_records_verified"] == 1
    assert (tmp_path / "clock_health.sqlite3").exists()
    assert called == [True]


def test_clock_health_persistence_failure_fails_closed(monkeypatch, tmp_path: Path):
    from sqlite3 import OperationalError

    from atlas.market_data import clock_health_store, okx

    monkeypatch.setattr(
        okx.OKXMarketDataProvider,
        "clock_health",
        lambda self: {
            "provider": "okx",
            "status": "MEASURED",
            "provider_time": "2026-12-15T00:00:00+00:00",
            "local_midpoint": "2026-12-15T00:00:00+00:00",
            "offset_ms": "1.000",
            "round_trip_ms": "10.000",
            "uncertainty_ms": "5.000",
        },
    )

    def fail_append(self, sample):
        raise OperationalError("disk unavailable")

    monkeypatch.setattr(clock_health_store.ClockHealthStore, "append", fail_append)
    status, payload = request(
        create_app(data_dir=tmp_path), "/api/v1/market-data/clock-health"
    )
    assert status == 503
    assert payload["error_code"] == "CLOCK_EVIDENCE_PERSISTENCE_FAILED"
    assert payload["status"] == "EVIDENCE_STORE_UNAVAILABLE"
    assert payload["pit_certified"] is False
    assert payload["execution_authorized"] is False


def test_clock_health_upstream_failure_fails_closed(monkeypatch, tmp_path: Path):
    from atlas.market_data import okx

    def unavailable(self):
        raise okx.OKXMarketDataError("provider clock unavailable")

    monkeypatch.setattr(okx.OKXMarketDataProvider, "clock_health", unavailable)
    status, payload = request(
        create_app(data_dir=tmp_path), "/api/v1/market-data/clock-health"
    )
    assert status == 503
    assert payload["status"] == "UNAVAILABLE"
    assert payload["error_code"] == "CLOCK_HEALTH_UNAVAILABLE"
    assert payload["pit_certified"] is False
    assert payload["pit_gate_passed"] is False
    assert payload["execution_authorized"] is False


def test_platform_health_is_protected_and_reports_unconfigured_apex(
    monkeypatch, tmp_path: Path
) -> None:
    from atlas.api import app as api_module

    monkeypatch.setattr(
        api_module,
        "platform_health",
        lambda: {
            "schema_version": "quant-platform.service-health.v1",
            "overall_status": "DEGRADED",
            "services": [
                {"service": "apex", "status": "NOT_CONFIGURED"},
                {"service": "atlas", "status": "ONLINE"},
                {"service": "chartanalyzer", "status": "ONLINE"},
            ],
            "components": {
                "specialists": {"registered": 15, "runtime_state": "NOT_TRACKED"},
                "risk_gate": "NOT_EXPOSED",
                "paper_execution": "DISABLED",
            },
            "execution_authorized": False,
            "order_routes_available": False,
        },
    )
    app = create_app(api_token="p" * 40, data_dir=tmp_path)
    assert request(app, "/api/v1/platform/health")[0] == 401
    status, payload = request(
        app, "/api/v1/platform/health", {"Authorization": "Bearer " + "p" * 40}
    )
    assert status == 200
    assert payload["overall_status"] == "DEGRADED"
    assert [item["status"] for item in payload["services"]] == [
        "NOT_CONFIGURED",
        "ONLINE",
        "ONLINE",
    ]
    assert payload["execution_authorized"] is False
    assert payload["order_routes_available"] is False
    assert payload["components"]["specialists"] == {
        "registered": 15,
        "runtime_state": "NOT_TRACKED",
    }
    assert payload["components"]["risk_gate"] == "NOT_EXPOSED"
    assert payload["components"]["paper_execution"] == "DISABLED"


def test_server_config_defaults_to_loopback(monkeypatch) -> None:
    monkeypatch.delenv("ATLAS_API_BIND_HOST", raising=False)
    monkeypatch.delenv("ATLAS_API_PORT", raising=False)
    config = resolve_server_config()
    assert config["host"] == "127.0.0.1"
    assert config["port"] == 8766


def test_private_bind_requires_token_and_tls(monkeypatch) -> None:
    monkeypatch.setenv("ATLAS_API_BIND_HOST", "192.168.1.20")
    monkeypatch.setenv("ATLAS_API_TOKEN", "")
    monkeypatch.delenv("ATLAS_API_TLS_CERT", raising=False)
    monkeypatch.delenv("ATLAS_API_TLS_KEY", raising=False)
    try:
        resolve_server_config()
    except ValueError as exc:
        assert "ATLAS_API_TOKEN" in str(exc)
    else:
        raise AssertionError("private binding must fail closed without a strong token")


def test_futures_universe_catalog_is_protected_and_read_only(monkeypatch, tmp_path: Path):
    from atlas.market_data import okx

    called = []
    monkeypatch.setattr(
        okx.OKXMarketDataProvider,
        "fetch_available_symbols",
        lambda self: (called.append(True) or ["ETHUSDT", "BTCUSDT", "BTCUSDT"]),
    )
    token = "u" * 40
    app = create_app(api_token=token, data_dir=tmp_path)

    denied_status, denied_payload = request(app, "/api/v1/market-data/futures-universe")
    assert denied_status == 401
    assert denied_payload["error"] == "unauthorized"
    assert called == []

    status, payload = request(
        app,
        "/api/v1/market-data/futures-universe",
        {"Authorization": f"Bearer {token}"},
    )
    assert status == 200
    assert payload["schema"] == "atlas.futures-universe-catalog.v1"
    assert payload["provider"] == "okx"
    assert payload["instrument_count"] == 2
    assert [item["instrument_id"] for item in payload["instruments"]] == [
        "BTC-USDT-SWAP", "ETH-USDT-SWAP"
    ]
    assert payload["registry_version"]
    assert payload["required_fields"] == [
        "candles", "mark_price", "index_price", "funding_rate", "open_interest"
    ]
    assert payload["diagnostic_only"] is True
    assert payload["risk_authorized"] is False
    assert payload["execution_authorized"] is False
    assert payload["order_submission_enabled"] is False
    assert called == [True]


def test_futures_universe_catalog_fails_closed_on_upstream_error(monkeypatch, tmp_path: Path):
    from atlas.market_data import okx

    def unavailable(self):
        raise okx.OKXMarketDataError("catalog unavailable")

    monkeypatch.setattr(okx.OKXMarketDataProvider, "fetch_available_symbols", unavailable)
    status, payload = request(
        create_app(data_dir=tmp_path), "/api/v1/market-data/futures-universe"
    )
    assert status == 503
    assert payload["schema"] == "atlas.futures-universe-catalog.v1"
    assert payload["status"] == "UNAVAILABLE"
    assert payload["execution_authorized"] is False
    assert payload["order_submission_enabled"] is False


def test_apex_snapshot_collect_route_requires_bearer_token(tmp_path: Path) -> None:
    app = create_app(api_token="c" * 40, data_dir=tmp_path)
    status, payload = request(app, "/api/v1/research/apex-snapshot/collect")
    assert status == 401
    assert payload["error"] == "unauthorized"


def test_apex_snapshot_collect_route_returns_read_only_source_export(monkeypatch, tmp_path: Path):
    import atlas.api.app as api_app
    from atlas.market_data import okx_snapshot
    monkeypatch.setattr(api_app, "clock_authority_ingestion_gate", _allow_clock_authority_gate)

    exported = SimpleNamespace(
        snapshot_id="snapshot-id",
        content_hash="a" * 64,
        provider="okx",
        symbol="BTC-USDT-SWAP",
        timeframe="1m",
        as_of=datetime.now(UTC),
        canonical_json='{"schema_version":"atlas.evidence.v2","payload":{"open_interest_unit":"BASE_ASSET"}}',
    )
    monkeypatch.setattr(
        okx_snapshot.OKXSnapshotAssembler,
        "fetch",
        lambda self, symbol, timeframe, limit: exported,
    )
    app = create_app(api_token="c" * 40, data_dir=tmp_path)
    status, payload = request(
        app,
        "/api/v1/research/apex-snapshot/collect",
        {"Authorization": "Bearer " + "c" * 40},
    )
    assert status == 200
    assert payload["snapshot_id"] == "snapshot-id"
    assert payload["provider"] == "okx"
    import json
    assert json.loads(payload["canonical_json"])["payload"]["open_interest_unit"] == "BASE_ASSET"
    assert payload["execution_mode"] == "READ_ONLY_RESEARCH"
    assert payload["execution_authorized"] is False
    assert payload["order_routes_available"] is False


def test_apex_snapshot_collect_rejects_non_pit_certified_provider(tmp_path: Path):
    app = create_app(api_token="c" * 40, data_dir=tmp_path)
    status, payload = request(
        app,
        "/api/v1/research/apex-snapshot/collect?provider=bybit",
        {"Authorization": "Bearer " + "c" * 40},
    )
    assert status == 422
    assert payload["error_code"] == "PROVIDER_NOT_PIT_CERTIFIED"
    assert payload["requested_provider"] == "bybit"
    assert payload["supported_providers"] == ["okx"]
    assert payload["provider_readiness"]["bybit"] == "PIT_NOT_CERTIFIED"


def test_apex_snapshot_analysis_route_requires_bearer_token(tmp_path: Path) -> None:
    app = create_app(api_token="z" * 40, data_dir=tmp_path)
    status, payload = post_json(app, "/api/v1/research/apex-snapshot/analyze", {"snapshot_id": "x"})
    assert status == 401
    assert payload["error"] == "unauthorized"


def test_apex_snapshot_analysis_route_is_research_only(monkeypatch, tmp_path: Path) -> None:
    import atlas.api.app as api_app
    from atlas.agents.base import AgentResult, SignalSide
    from atlas.integrations import apex_snapshot as snapshot_adapter
    monkeypatch.setattr(api_app, "clock_authority_ingestion_gate", _allow_clock_authority_gate)

    result = AgentResult(
        "market_regime", SignalSide.HOLD, 0.0, False, False, ("not enough evidence",)
    )
    scan = SimpleNamespace(
        symbol="BTCUSDT",
        timeframe="1m",
        source="bybit",
        latest_price=100.0,
        latest_timestamp=datetime.now(UTC),
        data_quality=SimpleNamespace(allowed=True, reasons=()),
        agent_results=(result,),
        consensus=result,
        final_decision=SimpleNamespace(
            side="HOLD",
            confidence=0.0,
            status="INCONCLUSIVE",
            evidence_for=(),
            evidence_against=(),
            reasoning=("insufficient",),
        ),
        audit=None,
        decision_history_id=123,
    )
    monkeypatch.setattr(snapshot_adapter, "analyze_apex_snapshot", lambda envelope: scan)
    monkeypatch.setattr(
        snapshot_adapter,
        "consume_apex_snapshot",
        lambda envelope: SimpleNamespace(snapshot_id=envelope["snapshot_id"]),
    )
    monkeypatch.setattr(
        snapshot_adapter,
        "build_engine_submission",
        lambda shared, result: {"proposal": {"action": "WAIT"}},
    )
    app = create_app(api_token="z" * 40, data_dir=tmp_path)
    envelope = {"snapshot_id": "a" * 64, "payload_json": '{"mark_price":"100"}'}
    status, payload = post_json(
        app,
        "/api/v1/research/apex-snapshot/analyze",
        envelope,
        {"Authorization": "Bearer " + "z" * 40},
    )
    assert status == 200
    assert payload["snapshot_id"] == envelope["snapshot_id"]
    assert payload["execution_mode"] == "READ_ONLY_RESEARCH"
    assert payload["execution_authorized"] is False
    assert payload["order_routes_available"] is False
    assert payload["final_adjudication"]["status"] == "INCONCLUSIVE"
    assert payload["submission"]["proposal"]["action"] == "WAIT"


def test_apex_snapshot_analysis_route_rejects_invalid_envelope(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path)
    status, payload = post_json(
        app, "/api/v1/research/apex-snapshot/analyze", {"snapshot_id": "bad"}
    )
    assert status == 422
    assert "snapshot identity" in payload["error"]


def test_apex_snapshot_analysis_route_fails_closed_without_stable_clock(tmp_path: Path) -> None:
    from test_apex_snapshot_consumer import _envelope

    app = create_app(data_dir=tmp_path)
    envelope = _envelope(candle_count=30)
    raw = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode()
    status, payload = request(
        app,
        "/api/v1/research/apex-snapshot/analyze",
        method="POST",
        body=raw,
    )
    assert status == 503
    assert payload["error_code"] == "CLOCK_AUTHORITY_INGESTION_GATE_BLOCKED"
    assert payload["clock_authority_gate"]["timestamp_ingestion_allowed"] is False
    assert payload["execution_authorized"] is False


def test_apex_snapshot_analysis_route_is_protected_and_never_authorizes_execution(
    tmp_path: Path, monkeypatch
) -> None:
    from test_apex_snapshot_consumer import _envelope, isolate_decision_journal
    import atlas.api.app as api_app

    monkeypatch.setattr(api_app, "clock_authority_ingestion_gate", _allow_clock_authority_gate)
    isolate_decision_journal(monkeypatch, tmp_path, history_id=4321)
    token = "a" * 40
    app = create_app(api_token=token, data_dir=tmp_path)
    envelope = _envelope(candle_count=30)
    raw = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode()

    denied_status, _ = request(
        app,
        "/api/v1/research/apex-snapshot/analyze",
        method="POST",
        body=raw,
    )
    assert denied_status == 401

    status, payload = request(
        app,
        "/api/v1/research/apex-snapshot/analyze",
        {"Authorization": f"Bearer {token}"},
        method="POST",
        body=raw,
    )
    assert status == 200
    assert payload["snapshot_id"] == envelope["snapshot_id"]
    assert payload["snapshot_content_hash"]
    assert len(payload["specialists"]) == 15
    assert payload["execution_mode"] == "READ_ONLY_RESEARCH"
    assert payload["execution_authorized"] is False
    assert payload["order_routes_available"] is False
    assert payload["decision_history_id"] == 4321
    assert not (tmp_path / "orders.sqlite3").exists()


def test_apex_snapshot_analysis_route_rejects_invalid_payload(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path)
    status, payload = request(
        app,
        "/api/v1/research/apex-snapshot/analyze",
        method="POST",
        body=b'{"snapshot_id":"invalid"}',
    )
    assert status == 422
    assert "error" in payload


def test_apex_snapshot_collect_maps_transport_failures_to_503(monkeypatch, tmp_path: Path):
    import atlas.api.app as api_app
    from atlas.market_data import okx_snapshot
    monkeypatch.setattr(api_app, "clock_authority_ingestion_gate", _allow_clock_authority_gate)
    from atlas.market_data.okx import OKXMarketDataError

    def fail_fetch(self, symbol, timeframe, limit):
        raise OKXMarketDataError(
            "OKX public API request failed for /api/v5/market/candles: "
            "<urlopen error [WinError 10061] connection refused>"
        )

    monkeypatch.setattr(okx_snapshot.OKXSnapshotAssembler, "fetch", fail_fetch)
    app = create_app(api_token="t" * 40, data_dir=tmp_path)
    status, payload = request(
        app,
        "/api/v1/research/apex-snapshot/collect",
        {"Authorization": "Bearer " + "t" * 40},
    )
    assert status == 503
    assert payload["error_code"] == "UPSTREAM_UNAVAILABLE"
    assert "WinError 10061" in payload["error"]


def test_apex_snapshot_collect_keeps_invalid_input_as_422(monkeypatch, tmp_path: Path):
    import atlas.api.app as api_app
    from atlas.market_data import okx_snapshot
    monkeypatch.setattr(api_app, "clock_authority_ingestion_gate", _allow_clock_authority_gate)

    def reject_input(self, symbol, timeframe, limit):
        raise ValueError("unsupported symbol")

    monkeypatch.setattr(okx_snapshot.OKXSnapshotAssembler, "fetch", reject_input)
    app = create_app(api_token="u" * 40, data_dir=tmp_path)
    status, payload = request(
        app,
        "/api/v1/research/apex-snapshot/collect",
        {"Authorization": "Bearer " + "u" * 40},
    )
    assert status == 422
    assert payload["error_code"] == "SNAPSHOT_REJECTED"


def test_nobitex_account_status_is_protected_and_never_probes_private_api(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NOBITEX_API_KEY", "do-not-return-this-api-key")
    monkeypatch.setenv("NOBITEX_API_PRIVATE_KEY", "do-not-return-this-private-key")
    app = create_app(api_token="n" * 40, data_dir=tmp_path)

    denied_status, _ = request(app, "/api/v1/account/nobitex/status")
    assert denied_status == 401

    status, payload = request(
        app,
        "/api/v1/account/nobitex/status",
        {"Authorization": "Bearer " + "n" * 40},
    )
    assert status == 200
    assert payload["credentials_configured"] is True
    assert payload["runtime_state"] == "CREDENTIALS_CONFIGURED_PROBE_REQUIRED"
    assert payload["private_api_probe"] == "NOT_PERFORMED"
    assert payload["account_snapshot"] == "NOT_AVAILABLE"
    assert payload["snapshot_consistency"] == "NON_ATOMIC_READ"
    assert payload["futures_risk_certified"] is False
    assert payload["execution_authorized"] is False
    assert payload["order_routes_available"] is False
    serialized = json.dumps(payload)
    assert "do-not-return-this" not in serialized


def test_nobitex_account_status_reports_missing_credentials_without_network(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("NOBITEX_API_KEY", raising=False)
    monkeypatch.delenv("NOBITEX_API_PRIVATE_KEY", raising=False)
    status, payload = request(create_app(data_dir=tmp_path), "/api/v1/account/nobitex/status")
    assert status == 200
    assert payload["credentials_configured"] is False
    assert payload["runtime_state"] == "CREDENTIALS_MISSING"
    assert payload["private_api_probe"] == "NOT_PERFORMED"
    assert payload["execution_authorized"] is False


def test_readiness_probe_preserves_http_503_as_blocked_not_offline(monkeypatch) -> None:
    from io import BytesIO
    from urllib.error import HTTPError

    from atlas.api import platform_health as health_module

    error = HTTPError(
        "http://chartanalyzer/api/v1/ready",
        503,
        "Service Unavailable",
        None,
        BytesIO(b'{"detail":{"status":"not_ready","database":"unavailable"}}'),
    )

    class FakeOpener:
        def open(self, request, timeout):
            raise error

    monkeypatch.setattr(health_module, "build_opener", lambda handler: FakeOpener())
    result = health_module._readiness_probe("chartanalyzer", "http://chartanalyzer/api/v1/ready")

    assert result["status"] == "BLOCKED"
    assert result["http_status"] == 503
    assert result["detail"] == {"status": "not_ready", "database": "unavailable"}


def test_readiness_probe_classifies_chartanalyzer_optional_database_limitations(
    monkeypatch,
) -> None:
    import json

    from atlas.api import platform_health as health_module

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            return json.dumps(
                {
                    "status": "ready_with_limitations",
                    "database": "disabled",
                    "capabilities": {
                        "liquidation_persistence": "DISABLED",
                        "liquidation_events": "BOUNDED_IN_MEMORY",
                    },
                }
            ).encode()

    class FakeOpener:
        def open(self, request, timeout):
            return FakeResponse()

    monkeypatch.setattr(health_module, "build_opener", lambda handler: FakeOpener())
    result = health_module._readiness_probe(
        "chartanalyzer", "http://chartanalyzer/api/v1/ready"
    )

    assert result["status"] == "READY_WITH_LIMITATIONS"
    assert result["reported_status"] == "ready_with_limitations"
    assert result["database"] == "disabled"
    assert result["capabilities"]["liquidation_events"] == "BOUNDED_IN_MEMORY"


def test_readiness_probe_classifies_apex_research_limitations(monkeypatch) -> None:
    import json

    from atlas.api import platform_health as health_module

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            return json.dumps(
                {
                    "operational_status": "PAPER_RESEARCH_READY_WITH_LIMITATIONS",
                    "capabilities": {"live_execution": "DISABLED"},
                }
            ).encode()

    class FakeOpener:
        def open(self, request, timeout):
            return FakeResponse()

    monkeypatch.setattr(health_module, "build_opener", lambda handler: FakeOpener())
    result = health_module._readiness_probe("apex", "http://apex/api/readiness")

    assert result["status"] == "READY_WITH_LIMITATIONS"
    assert result["reported_status"] == "PAPER_RESEARCH_READY_WITH_LIMITATIONS"
    assert result["capabilities"]["live_execution"] == "DISABLED"


def test_platform_health_marks_operational_gaps_degraded_even_when_services_are_online(
    monkeypatch, tmp_path: Path
) -> None:
    from atlas.api import platform_health as health_module

    def online_probe(service: str, url: str | None, timeout: float = 1.5):
        result: dict[str, Any] = {"service": service, "status": "ONLINE"}
        if service == "apex":
            result["components"] = {
                "collector": "READY",
                "pit_store": "CONNECTED_READ_ONLY",
                "safety": "PASS",
            }
        return result

    monkeypatch.setenv("ATLAS_DECISION_HISTORY_DB", str(tmp_path / "no-telemetry.db"))
    monkeypatch.setattr(health_module, "_probe", online_probe)
    monkeypatch.setattr(
        health_module,
        "_readiness_probe",
        lambda service, url, timeout=1.5: {
            "status": "READY_WITH_LIMITATIONS",
            "database": "disabled" if service == "chartanalyzer" else None,
            "capabilities": {
                "liquidation_persistence": "DISABLED"
                if service == "chartanalyzer"
                else None
            },
        },
    )
    payload = health_module.platform_health()

    assert all(item["status"] == "ONLINE" for item in payload["services"])
    assert payload["service_status"] == "ONLINE"
    assert payload["overall_status"] == "DEGRADED"
    assert payload["operational_readiness"] == "BLOCKED"
    assert "DATA_QUALITY_NOT_CERTIFIED" in payload["operational_blockers"]
    assert "SPECIALIST_RUNTIME_NOT_TRACKED" in payload["operational_blockers"]
    assert "RISK_GATE_NOT_CERTIFIED" in payload["operational_blockers"]
    assert "PAPER_EXECUTION_NOT_READY" in payload["operational_blockers"]
    assert payload["components"]["apex_readiness"] == "READY_WITH_LIMITATIONS"
    assert payload["components"]["chartanalyzer_readiness"] == "READY_WITH_LIMITATIONS"
    assert "CHARTANALYZER_READINESS_BLOCKED" not in payload["operational_blockers"]
    assert (
        "CHARTANALYZER_DURABLE_LIQUIDATION_PERSISTENCE_DISABLED"
        in payload["operational_warnings"]
    )
    assert "APEX_READINESS_BLOCKED" not in payload["operational_blockers"]
    assert payload["execution_authorized"] is False
    assert payload["order_routes_available"] is False


def test_platform_health_reports_durable_specialist_telemetry_and_unvalidated_model_class(
    monkeypatch, tmp_path
):
    from atlas.api import platform_health as health_module

    monkeypatch.setenv("ATLAS_DECISION_HISTORY_DB", str(tmp_path / "missing.db"))
    monkeypatch.setattr(
        health_module,
        "_probe",
        lambda service, url, timeout=1.5: {
            "service": service,
            "status": "ONLINE",
            "http_status": 200,
            "reported_status": "ok",
        },
    )
    monkeypatch.setattr(
        health_module, "_readiness_probe",
        lambda service, url, timeout=1.5: {"status": "READY"},
    )
    first = health_module.platform_health()
    assert first["components"]["specialists"]["runtime_state"] == "NOT_TRACKED"
    assert "SPECIALIST_RUNTIME_NOT_TRACKED" in first["operational_blockers"]


def test_platform_health_accepts_fresh_hash_verified_fifteen_agent_telemetry(monkeypatch, tmp_path):
    from atlas.agents.base import AgentResult, SignalSide
    from atlas.agents.orchestrator import WEIGHTS
    from atlas.analysis.decision_history import save_snapshot
    from atlas.analysis.final_adjudicator import adjudicate
    from atlas.api import platform_health as health_module

    db = tmp_path / "runtime.db"
    reports = tuple(
        AgentResult(name, SignalSide.HOLD, 0.0, False, False, ("no vote",)) for name in WEIGHTS
    )
    timings = {name: 0.1 for name in WEIGHTS}
    decision = adjudicate(reports, {})
    save_snapshot(
        symbol="BTC-USDT-SWAP",
        timeframe="1m",
        timestamp=datetime.now(UTC),
        price=100.0,
        context={},
        specialists=reports,
        decision=decision,
        specialist_execution_ms=timings,
        database=db,
    )
    monkeypatch.setenv("ATLAS_DECISION_HISTORY_DB", str(db))
    monkeypatch.setattr(
        health_module,
        "_probe",
        lambda service, url, timeout=1.5: {
            "service": service,
            "status": "ONLINE",
            "http_status": 200,
            "reported_status": "ok",
        },
    )
    monkeypatch.setattr(
        health_module, "_readiness_probe",
        lambda service, url, timeout=1.5: {"status": "READY"},
    )
    payload = health_module.platform_health()
    specialists = payload["components"]["specialists"]
    assert specialists["runtime_state"] == "TRACKED"
    assert specialists["tracked_agents"] == 15
    assert specialists["journal_integrity"] == "PASS"
    assert len(specialists["agent_timings"]) == 15
    assert {item["agent_id"] for item in specialists["agent_timings"]} == set(WEIGHTS)
    assert all(item["execution_ms"] >= 0 for item in specialists["agent_timings"])
    assert "SPECIALIST_RUNTIME_NOT_TRACKED" not in payload["operational_blockers"]
    assert "SPECIALIST_MODELS_NOT_VALIDATED" in payload["operational_blockers"]



def test_clock_drift_summary_is_unknown_without_creating_store(tmp_path: Path):
    status, payload = request(
        create_app(data_dir=tmp_path), "/api/v1/market-data/clock-health/summary"
    )
    assert status == 200
    assert payload["status"] == "UNKNOWN"
    assert payload["sample_count"] == 0
    assert payload["pit_certified"] is False
    assert payload["execution_authorized"] is False
    assert not (tmp_path / "clock_health.sqlite3").exists()


def test_clock_drift_summary_returns_metrics_from_verified_journal(tmp_path: Path):
    from atlas.market_data.clock_health_store import ClockHealthSample, ClockHealthStore

    database = tmp_path / "clock_health.sqlite3"
    store = ClockHealthStore(database)
    for index, offset in enumerate(("1.000", "2.000", "100.000")):
        recorded = datetime(2026, 12, 15, tzinfo=UTC).replace(second=index * 10)
        store.append(ClockHealthSample(
            provider="okx", status="MEASURED",
            provider_time=recorded.isoformat(), local_midpoint=recorded.isoformat(),
            offset_ms=offset, round_trip_ms="20.000", uncertainty_ms="10.000",
            recorded_at=recorded.isoformat(),
        ))
    store.close()
    status, payload = request(
        create_app(data_dir=tmp_path), "/api/v1/market-data/clock-health/summary?limit=3"
    )
    assert status == 200
    assert payload["integrity"] == "VALID"
    assert payload["sample_count"] == 3
    assert payload["metrics"]["offset_median_ms"] == 2.0
    assert payload["metrics"]["offset_mad_ms"] == 1.0
    assert payload["classification"] == "NOT_EVALUATED"
    assert payload["thresholds"] is None
    assert payload["pit_gate_passed"] is False
    assert payload["execution_authorized"] is False


def test_clock_drift_summary_fails_closed_on_broken_journal(tmp_path: Path):
    from atlas.market_data.clock_health_store import ClockHealthSample, ClockHealthStore

    database = tmp_path / "clock_health.sqlite3"
    store = ClockHealthStore(database)
    store.append(ClockHealthSample(
        provider="okx", status="MEASURED",
        provider_time="2026-12-15T00:00:00+00:00",
        local_midpoint="2026-12-15T00:00:00+00:00",
        offset_ms="1.000", round_trip_ms="10.000", uncertainty_ms="5.000",
        recorded_at="2026-12-15T00:00:01+00:00",
    ))
    store._db.execute("DROP TRIGGER clock_health_no_update")
    store._db.execute("UPDATE clock_health_samples SET payload_json='{}'")
    store._db.commit()
    store.close()
    status, payload = request(
        create_app(data_dir=tmp_path), "/api/v1/market-data/clock-health/summary"
    )
    assert status == 503
    assert payload["integrity"] == "BROKEN"
    assert payload["pit_certified"] is False
    assert payload["execution_authorized"] is False


def test_clock_drift_summary_rejects_invalid_limit(tmp_path: Path):
    status, payload = request(
        create_app(data_dir=tmp_path), "/api/v1/market-data/clock-health/summary?limit=10001"
    )
    assert status == 422
    assert "limit" in payload["error"]



def test_clock_drift_summary_requires_bearer_token(tmp_path: Path):
    app = create_app(api_token="d" * 40, data_dir=tmp_path)
    denied_status, denied_payload = request(
        app, "/api/v1/market-data/clock-health/summary"
    )
    assert denied_status == 401
    assert denied_payload["error"] == "unauthorized"
    status, payload = request(
        app,
        "/api/v1/market-data/clock-health/summary",
        {"Authorization": "Bearer " + "d" * 40},
    )
    assert status == 200
    assert payload["status"] == "UNKNOWN"


def test_apex_snapshot_collect_can_skip_operational_metadata_for_compact_pit(
    monkeypatch, tmp_path: Path
):
    import atlas.api.app as api_app
    from atlas.market_data import okx_snapshot
    monkeypatch.setattr(api_app, "clock_authority_ingestion_gate", _allow_clock_authority_gate)

    exported = SimpleNamespace(
        snapshot_id="compact-snapshot",
        content_hash="b" * 64,
        provider="okx",
        symbol="ETH-USDT-SWAP",
        timeframe="1m",
        as_of=datetime.now(UTC),
        canonical_json='{"schema_version":"atlas.evidence.v2"}',
    )
    observed = {}

    def fetch(self, symbol, timeframe, limit, *, include_operational_metadata=True):
        observed["scope"] = (symbol, timeframe, limit)
        observed["include_operational_metadata"] = include_operational_metadata
        return exported

    monkeypatch.setattr(okx_snapshot.OKXSnapshotAssembler, "fetch", fetch)
    app = create_app(api_token="m" * 40, data_dir=tmp_path)
    status, payload = request(
        app,
        "/api/v1/research/apex-snapshot/collect?symbol=ETHUSDT&timeframe=1m&limit=30&operational_metadata=false",
        {"Authorization": "Bearer " + "m" * 40},
    )

    assert status == 200
    assert payload["snapshot_id"] == "compact-snapshot"
    assert observed["scope"] == ("ETHUSDT", "1m", 30)
    assert observed["include_operational_metadata"] is False
    assert payload["execution_authorized"] is False


def test_apex_snapshot_collect_uses_cached_bulk_context(monkeypatch, tmp_path: Path):
    import atlas.api.app as api_app
    from atlas.market_data import okx_snapshot
    monkeypatch.setattr(api_app, "clock_authority_ingestion_gate", _allow_clock_authority_gate)

    exported = SimpleNamespace(
        snapshot_id="bulk-snapshot",
        content_hash="c" * 64,
        provider="okx",
        symbol="SOL-USDT-SWAP",
        timeframe="1m",
        as_of=datetime.now(UTC),
        canonical_json='{"schema_version":"atlas.evidence.v2"}',
    )
    observed = {}
    context = {"schema": "atlas.okx-bulk-market-context.v1"}
    monkeypatch.setattr(api_app, "_APEX_BULK_CONTEXT_CACHE", None)
    monkeypatch.setattr(
        okx_snapshot.OKXSnapshotAssembler,
        "fetch_bulk_context",
        lambda self: observed.setdefault("bulk_fetch", True) and context,
    )

    def fetch(
        self, symbol, timeframe, limit, *,
        include_operational_metadata=True, bulk_context=None,
    ):
        observed["scope"] = (symbol, timeframe, limit)
        observed["include_operational_metadata"] = include_operational_metadata
        observed["bulk_context"] = bulk_context
        return exported

    monkeypatch.setattr(okx_snapshot.OKXSnapshotAssembler, "fetch", fetch)
    app = create_app(api_token="n" * 40, data_dir=tmp_path)
    status, payload = request(
        app,
        "/api/v1/research/apex-snapshot/collect?symbol=SOLUSDT&timeframe=1m&limit=30&operational_metadata=false&bulk_context=true",
        {"Authorization": "Bearer " + "n" * 40},
    )
    assert status == 200
    assert payload["snapshot_id"] == "bulk-snapshot"
    assert observed["bulk_fetch"] is True
    assert observed["scope"] == ("SOLUSDT", "1m", 30)
    assert observed["include_operational_metadata"] is False
    assert observed["bulk_context"] is context



def test_https_clock_route_persists_diagnostic_without_pit_authorization(tmp_path, monkeypatch):
    from atlas.market_data import https_time_monitor
    from atlas.market_data.clock_health_store import ClockHealthSample, ClockHealthStore

    sample = ClockHealthSample(
        provider="timeapi_io",
        status="MEASURED",
        provider_time="2026-12-16T22:00:00+00:00",
        local_midpoint="2026-12-16T21:59:58.500000+00:00",
        offset_ms="1500.000",
        round_trip_ms="400.000",
        uncertainty_ms="250.000",
        recorded_at="2026-12-16T22:00:00+00:00",
    )
    monkeypatch.setattr(https_time_monitor, "collect_https_clock_sample", lambda: sample)
    app = create_app(data_dir=tmp_path)
    status, payload = request(app, "/api/v1/market-data/clock-health/https")
    assert status == 200
    assert payload["provider"] == "timeapi_io"
    assert payload["evidence_persisted"] is True
    assert payload["journal_integrity"] == "VALID"
    assert payload["pit_certified"] is False
    assert payload["pit_gate_passed"] is False
    assert payload["execution_authorized"] is False

    store = ClockHealthStore(tmp_path / "clock_health.sqlite3")
    assert store.verify() == (True, 1, None)
    assert store.recent()[0]["provider"] == "timeapi_io"
    store.close()


def test_clock_summary_ignores_https_provider_rows_in_okx_statistics(tmp_path):
    from atlas.market_data.clock_health_store import ClockHealthSample, ClockHealthStore

    database = tmp_path / "clock_health.sqlite3"
    store = ClockHealthStore(database)
    store.append(ClockHealthSample(
        provider="okx", status="MEASURED",
        provider_time="2026-12-16T22:00:00+00:00",
        local_midpoint="2026-12-16T21:59:59.990000+00:00",
        offset_ms="10.000", round_trip_ms="20.000", uncertainty_ms="10.000",
        recorded_at="2026-12-16T22:00:00+00:00",
    ))
    store.append(ClockHealthSample(
        provider="timeapi_io", status="MEASURED",
        provider_time="2026-12-16T22:00:00+00:00",
        local_midpoint="2026-12-16T21:59:58.500000+00:00",
        offset_ms="1500.000", round_trip_ms="400.000", uncertainty_ms="250.000",
        recorded_at="2026-12-16T22:00:00+00:00",
    ))
    store.close()

    status, payload = request(
        create_app(data_dir=tmp_path), "/api/v1/market-data/clock-health/summary"
    )
    assert status == 200
    assert payload["sample_count"] == 1
    assert payload["metrics"]["offset_median_ms"] == 10.0
    assert payload["ignored_non_okx_samples"] == 1
    assert payload["pit_certified"] is False



def test_clock_authority_status_is_read_only_when_journal_is_missing(tmp_path):
    app = create_app(data_dir=tmp_path)
    status, payload = request(app, "/api/v1/market-data/clock-authority")
    assert status == 200
    assert payload["schema"] == "atlas.clock-authority.status.v1"
    assert payload["status"] == "NOT_INITIALIZED"
    assert payload["journal_integrity"] == "NOT_INITIALIZED"
    assert payload["timestamp_ingestion_allowed"] is False
    assert payload["ingestion_gate"]["status"] == "BLOCKED"
    assert payload["ingestion_gate"]["timestamp_ingestion_allowed"] is False
    assert payload["pit_certified"] is False
    assert payload["execution_authorized"] is False
    assert not (tmp_path / "clock_authority.sqlite3").exists()


def test_clock_authority_status_reads_latest_verified_cycle(tmp_path):
    from atlas.market_data.clock_authority.journal import ClockAuthorityJournal

    journal = ClockAuthorityJournal(tmp_path / "clock_authority.sqlite3")
    journal.append({"type": "AUTHORITY_CYCLE", "recorded_at": "2026-12-17T00:00:00+00:00",
                    "policy": {"status": "BLOCKED", "timestamp_ingestion_allowed": False,
                               "reasons": ["INDEPENDENT_CLOCK_QUORUM_MISSING"],
                               "consensus": {"status": "CONSENSUS", "offset_ms": 1.0}}})
    journal.append({"type": "OBSERVATION", "source_id": "ntp-a", "protocol": "NTP",
                    "offset_ms": 2.5, "round_trip_ms": 12.0,
                    "uncertainty_ms": 8.0, "independence_verified": False})
    journal.append({"type": "AUTHORITY_CYCLE", "recorded_at": "2026-12-17T00:01:00+00:00",
                    "policy": {"status": "BLOCKED", "timestamp_ingestion_allowed": False,
                               "reasons": ["WINDOWS_TIME_NOT_SYNCHRONIZED"],
                               "consensus": {"status": "CONSENSUS", "offset_ms": 2.0}}})
    journal.close()

    status, payload = request(create_app(data_dir=tmp_path),
                              "/api/v1/market-data/clock-authority")
    assert status == 200
    assert payload["status"] == "AVAILABLE"
    assert payload["journal_integrity"] == "VALID"
    assert payload["journal_records_verified"] == 3
    assert payload["last_cycle"]["recorded_at"] == "2026-12-17T00:01:00+00:00"
    assert payload["observations"] == [{
        "type": "OBSERVATION", "source_id": "ntp-a", "protocol": "NTP",
        "offset_ms": 2.5, "round_trip_ms": 12.0,
        "uncertainty_ms": 8.0, "independence_verified": False,
    }]
    assert payload["offset_drift_ms"] == 1.0
    assert payload["authority_policy_status"] == "BLOCKED"
    assert payload["authority_policy_reasons"] == ["WINDOWS_TIME_NOT_SYNCHRONIZED"]
    assert payload["timestamp_ingestion_allowed"] is False
    assert payload["ingestion_gate"]["status"] == "BLOCKED"
    assert payload["ingestion_gate"]["timestamp_ingestion_allowed"] is False
    assert payload["pit_certified"] is False
    assert payload["execution_authorized"] is False
    assert payload["live_trading_enabled"] is False


def test_clock_authority_status_requires_bearer_token(tmp_path, monkeypatch):
    monkeypatch.delenv("ATLAS_CLOCK_AUTHORITY_TOKEN", raising=False)
    app = create_app(api_token="t" * 40, data_dir=tmp_path)
    status, payload = request(app, "/api/v1/market-data/clock-authority")
    assert status == 401
    assert payload["error"] == "unauthorized"


def test_clock_authority_status_accepts_dedicated_read_only_token(tmp_path, monkeypatch):
    monkeypatch.delenv("ATLAS_CLOCK_AUTHORITY_TOKEN", raising=False)
    monkeypatch.setenv("CHARTANALYZER_READONLY_TOKEN", "c" * 40)
    app = create_app(api_token="t" * 40, data_dir=tmp_path)
    status, payload = request(
        app, "/api/v1/market-data/clock-authority",
        {"Authorization": "Bearer " + "c" * 40},
    )
    assert status == 200
    assert payload["status"] == "NOT_INITIALIZED"
    assert payload["execution_authorized"] is False


def test_clock_authority_accepts_chartanalyzer_token_alongside_apex_token(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("ATLAS_CLOCK_AUTHORITY_TOKEN", "a" * 40)
    monkeypatch.setenv("CHARTANALYZER_READONLY_TOKEN", "c" * 40)
    app = create_app(api_token="t" * 40, data_dir=tmp_path)
    status, payload = request(
        app,
        "/api/v1/market-data/clock-authority",
        {"Authorization": "Bearer " + "c" * 40},
    )
    assert status == 200
    assert payload["status"] == "NOT_INITIALIZED"
    assert payload["execution_authorized"] is False


def test_clock_authority_status_fails_closed_on_broken_journal(tmp_path):
    from atlas.market_data.clock_authority.journal import ClockAuthorityJournal

    database = tmp_path / "clock_authority.sqlite3"
    journal = ClockAuthorityJournal(database)
    journal.append({"type": "AUTHORITY_CYCLE", "policy": {"status": "BLOCKED"}})
    journal.db.execute("DROP TRIGGER clock_authority_no_update")
    journal.db.execute("UPDATE clock_authority_events SET event_json='{}'")
    journal.db.commit()
    journal.close()

    status, payload = request(create_app(data_dir=tmp_path),
                              "/api/v1/market-data/clock-authority")
    assert status == 503
    assert payload["journal_integrity"] == "BROKEN"
    assert payload["timestamp_ingestion_allowed"] is False
    assert payload["pit_certified"] is False
    assert payload["execution_authorized"] is False


def test_local_time_health_gate_is_authenticated_and_fail_closed(tmp_path):
    app = create_app(api_token="a" * 40, data_dir=tmp_path)
    status, payload = request(app, "/api/v1/market-data/clock-health/gate")
    assert status == 401
    assert payload == {"error": "unauthorized"}

    status, payload = request(
        app,
        "/api/v1/market-data/clock-health/gate",
        headers={"Authorization": "Bearer " + "a" * 40},
    )
    assert status == 503
    assert payload["status"] == "BLOCKED"
    assert payload["timestamp_ingestion_allowed"] is False
    assert payload["pit_certified"] is False
    assert payload["pit_gate_passed"] is False
    assert payload["execution_authorized"] is False


def _write_clock_authority_cycle(
    data_dir: Path,
    *,
    recorded_at: str | None = None,
    independent_groups: int = 2,
    independence_verified: bool = True,
    uncertainty_ms: float = 50.0,
    policy_status: str = "PASS_FOR_LOCAL_TIMESTAMPING",
    timestamp_ingestion_allowed: bool = True,
    cycle_count: int = 3,
) -> None:
    from atlas.market_data.clock_authority.journal import ClockAuthorityJournal

    base_time = datetime.fromisoformat(recorded_at) if recorded_at else datetime.now(UTC)
    journal = ClockAuthorityJournal(data_dir / "clock_authority.sqlite3")
    groups = ["group-a", "group-b"] if independent_groups >= 2 else ["group-a", "group-a"]
    for cycle_index in range(cycle_count):
        for source_id, group in zip(("ntp-a", "ntp-b"), groups, strict=True):
            journal.append({
                "type": "OBSERVATION",
                "source_id": source_id,
                "protocol": "NTP",
                "independence_group": group,
                "independence_verified": independence_verified,
                "offset_ms": 40.0 + cycle_index * 0.01,
                "round_trip_ms": 30.0,
                "uncertainty_ms": uncertainty_ms,
            })
        journal.append({
            "type": "AUTHORITY_CYCLE",
            "recorded_at": (base_time - timedelta(seconds=120 - cycle_index * 60)).isoformat(),
            "policy": {
                "status": policy_status,
                "timestamp_ingestion_allowed": timestamp_ingestion_allowed,
                "reasons": [] if timestamp_ingestion_allowed else ["CLOCK_OFFSET_OUT_OF_TOLERANCE"],
                "windows_sync_age_seconds": 30.0,
                "windows_sync_max_age_seconds": 1800.0,
                "consensus": {
                    "status": "CONSENSUS" if timestamp_ingestion_allowed else "NO_QUORUM",
                    "accepted_sources": ["ntp-a", "ntp-b"],
                    "independent_groups": independent_groups,
                    "offset_ms": 40.0,
                    "offset_mad_ms": 1.0,
                    "uncertainty_ms": uncertainty_ms,
                },
            },
        })
    journal.close()


def test_clock_authority_ingestion_gate_is_authenticated_and_fresh(tmp_path):
    app = create_app(api_token="g" * 40, data_dir=tmp_path)
    denied_status, denied = request(
        app, "/api/v1/market-data/clock-authority/ingestion-gate"
    )
    assert denied_status == 401
    assert denied["error"] == "unauthorized"

    _write_clock_authority_cycle(tmp_path)
    status, payload = request(
        app,
        "/api/v1/market-data/clock-authority/ingestion-gate",
        {"Authorization": "Bearer " + "g" * 40},
    )
    assert status == 200
    assert payload["schema"] == "atlas.clock-authority.ingestion-gate.v1"
    assert payload["status"] == "PASS_FOR_LOCAL_TIMESTAMPING"
    assert payload["timestamp_ingestion_allowed"] is True
    assert payload["journal_integrity"] == "VALID"
    assert payload["consensus"]["verified_independent_groups"] == 2
    assert payload["pit_certified"] is False
    assert payload["execution_authorized"] is False


def test_clock_authority_ingestion_gate_rejects_stale_cycle_and_unverified_sources(tmp_path):
    stale_root = tmp_path / "stale"
    stale_root.mkdir()
    _write_clock_authority_cycle(
        stale_root,
        recorded_at=(datetime.now(UTC) - timedelta(seconds=181)).isoformat(),
    )
    stale_status, stale = request(
        create_app(api_token="h" * 40, data_dir=stale_root),
        "/api/v1/market-data/clock-authority/ingestion-gate",
        {"Authorization": "Bearer " + "h" * 40},
    )
    assert stale_status == 503
    assert "CLOCK_AUTHORITY_CYCLE_STALE" in stale["reasons"]

    unverified_root = tmp_path / "unverified"
    unverified_root.mkdir()
    _write_clock_authority_cycle(
        unverified_root,
        independent_groups=1,
        independence_verified=False,
    )
    unverified_status, unverified = request(
        create_app(api_token="i" * 40, data_dir=unverified_root),
        "/api/v1/market-data/clock-authority/ingestion-gate",
        {"Authorization": "Bearer " + "i" * 40},
    )
    assert unverified_status == 503
    assert "CLOCK_AUTHORITY_INDEPENDENCE_EVIDENCE_INSUFFICIENT" in unverified["reasons"]


def test_apex_snapshot_export_is_blocked_when_central_clock_authority_is_missing(tmp_path):
    app = create_app(api_token="b" * 40, data_dir=tmp_path)
    status, payload = request(
        app,
        "/api/v1/research/apex-snapshot/collect?symbol=BTCUSDT",
        headers={"Authorization": "Bearer " + "b" * 40},
    )
    assert status == 503
    assert payload["error_code"] == "CLOCK_AUTHORITY_INGESTION_GATE_BLOCKED"
    assert payload["clock_authority_gate"]["timestamp_ingestion_allowed"] is False
    assert "CLOCK_AUTHORITY_JOURNAL_NOT_VALID" in payload["clock_authority_gate"]["reasons"]
    assert payload["execution_authorized"] is False
    assert payload["order_routes_available"] is False


def test_apex_snapshot_export_uses_central_authority_not_legacy_https_gate(monkeypatch, tmp_path):
    import atlas.api.app as api_app
    from atlas.market_data import okx_snapshot

    _write_clock_authority_cycle(tmp_path)
    monkeypatch.setattr(
        api_app,
        "local_time_health_gate",
        lambda _request: (_ for _ in ()).throw(AssertionError("legacy gate must not block PIT")),
    )
    exported = SimpleNamespace(
        snapshot_id="central-clock-snapshot",
        content_hash="d" * 64,
        provider="okx",
        symbol="BTC-USDT-SWAP",
        timeframe="1m",
        as_of=datetime.now(UTC),
        canonical_json='{"schema_version":"atlas.evidence.v2"}',
    )
    monkeypatch.setattr(
        okx_snapshot.OKXSnapshotAssembler,
        "fetch",
        lambda self, symbol, timeframe, limit, **kwargs: exported,
    )
    app = create_app(api_token="j" * 40, data_dir=tmp_path)
    status, payload = request(
        app,
        "/api/v1/research/apex-snapshot/collect?symbol=BTCUSDT&timeframe=1m&limit=64",
        {"Authorization": "Bearer " + "j" * 40},
    )
    assert status == 200
    assert payload["snapshot_id"] == "central-clock-snapshot"
    assert payload["execution_authorized"] is False


async def _allow_clock_authority_gate(_request):
    from starlette.responses import JSONResponse

    return JSONResponse(
        {
            "schema": "atlas.clock-authority.ingestion-gate.v1",
            "status": "PASS_FOR_LOCAL_TIMESTAMPING",
            "timestamp_ingestion_allowed": True,
            "reasons": [],
            "pit_certified": False,
            "execution_authorized": False,
            "live_trading_enabled": False,
        },
        status_code=200,
    )


def test_clock_authority_ingestion_gate_requires_three_stable_cycles(tmp_path):
    _write_clock_authority_cycle(tmp_path, cycle_count=2)
    status, payload = request(
        create_app(api_token="s" * 40, data_dir=tmp_path),
        "/api/v1/market-data/clock-authority/ingestion-gate",
        {"Authorization": "Bearer " + "s" * 40},
    )
    assert status == 503
    assert payload["timestamp_ingestion_allowed"] is False
    assert "CLOCK_AUTHORITY_STABILITY_QUORUM_PENDING" in payload["reasons"]



def test_order_book_pit_gate_is_authenticated_and_fails_closed(tmp_path, monkeypatch):
    monkeypatch.delenv("ATLAS_ORDER_BOOK_DB", raising=False)
    app = create_app(api_token="o" * 40, data_dir=tmp_path)
    denied_status, denied = request(app, "/api/v1/market-data/order-book/pit-gate")
    assert denied_status == 401
    assert denied["error"] == "unauthorized"

    _write_clock_authority_cycle(tmp_path)
    status, payload = request(
        app,
        "/api/v1/market-data/order-book/pit-gate?symbol=BTCUSDT",
        {"Authorization": "Bearer " + "o" * 40},
    )
    assert status == 503
    assert payload["schema"] == "atlas.order-book.pit-gate.v1"
    assert payload["pit_eligible"] is False
    assert payload["clock_authority_gate"]["timestamp_ingestion_allowed"] is True
    assert payload["execution_authorized"] is False
    assert payload["order_submission_enabled"] is False


def test_order_book_pit_gate_passes_only_with_live_reconstructed_book_and_clock(
    tmp_path, monkeypatch
):
    from atlas.market_data.order_book_journal import OrderBookJournal

    monkeypatch.delenv("ATLAS_ORDER_BOOK_DB", raising=False)
    _write_clock_authority_cycle(tmp_path)
    now = datetime.now(UTC)
    journal = OrderBookJournal(tmp_path / "order_book.sqlite3")
    journal.invalidate_stream(
        source="bybit",
        instrument="BTCUSDT",
        received_at=now,
        reason="test connection boundary",
    )
    journal.record_snapshot(
        source="bybit",
        instrument="BTCUSDT",
        bids=[["99", "2"]],
        asks=[["101", "3"]],
        observed_at=now - timedelta(milliseconds=100),
        received_at=now - timedelta(milliseconds=50),
        processed_at=now - timedelta(milliseconds=25),
        timestamp_precision="ms",
        source_clock="BYBIT_ORDERBOOK_CTS",
        sequence=100,
        raw_payload={
            "type": "snapshot",
            "data": {"s": "BTCUSDT", "u": 100},
            "cts": int((now - timedelta(milliseconds=100)).timestamp() * 1000),
        },
        as_of=now,
        max_age_seconds=5,
    )
    journal.record_bybit_delta(
        source="bybit",
        instrument="BTCUSDT",
        update_id=101,
        observed_at=now - timedelta(milliseconds=20),
        received_at=now - timedelta(milliseconds=10),
        processed_at=now,
        timestamp_precision="ms",
        raw_payload={
            "type": "delta",
            "data": {"s": "BTCUSDT", "u": 101},
            "cts": int((now - timedelta(milliseconds=20)).timestamp() * 1000),
        },
        reconstruction_accepted=True,
        reconstruction_reason="delta applied",
    )

    status, payload = request(
        create_app(api_token="p" * 40, data_dir=tmp_path),
        "/api/v1/market-data/order-book/pit-gate?symbol=BTCUSDT",
        {"Authorization": "Bearer " + "p" * 40},
    )
    assert status == 200
    assert payload["pit_eligible"] is True
    assert payload["sequence_state"] == "SYNCHRONIZED"
    assert payload["last_sequence"] == 101
    assert payload["clock_authority_allowed"] is True
    assert payload["execution_authorized"] is False

def test_ohlcv_read_endpoint_fails_closed_when_no_strong_token_is_configured(monkeypatch, tmp_path: Path):
    for key in ("ATLAS_OHLCV_READ_TOKEN", "ATLAS_READONLY_TOKEN", "CHARTANALYZER_READONLY_TOKEN", "ATLAS_API_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    app = create_app(api_token="", data_dir=tmp_path)
    status, payload = request(app, "/api/v1/market-data/ohlcv?symbol=BTCUSDT&timeframe=1m")
    assert status == 503
    assert payload["error_code"] == "OHLCV_AUTH_NOT_CONFIGURED"
    assert payload["risk_authorized"] is False


def test_ohlcv_read_endpoint_requires_dedicated_bearer_auth_and_returns_contract(tmp_path: Path, monkeypatch):
    import sqlite3
    from datetime import UTC, datetime
    from decimal import Decimal
    from atlas.market_data.base import OHLCV
    from atlas.research.ohlcv_store import OHLCVDatasetStore

    db_path = tmp_path / "atlas_market_data.sqlite3"
    store = OHLCVDatasetStore(db_path)
    legacy = OHLCV(
        datetime(2026, 11, 18, 23, 15, tzinfo=UTC),
        Decimal("100"), Decimal("110"), Decimal("90"), Decimal("105"),
        Decimal("12.5"), "BTCUSDT", "15m", "bybit",
    )
    assert store.add_candles([legacy]) == 1
    with sqlite3.connect(db_path) as db:
        db.execute("""CREATE TABLE market_events(
            event_id TEXT PRIMARY KEY, venue TEXT, symbol TEXT, market_type TEXT, kind TEXT,
            exchange_ts_ms INTEGER, received_at TEXT, available_at TEXT, observed_at TEXT,
            source TEXT, raw_payload_hash TEXT, payload_json TEXT)""")
        payload = {
            "schema": "atlas.candle.v1", "interval": "1m",
            "open_time_ms": 1798402560000, "close_time_ms": 1798402619999,
            "open": "100.10", "high": "101.20", "low": "99.90", "close": "100.80",
            "volume_base": "12.345", "turnover_quote": "1244.0", "is_closed": True,
        }
        import json
        db.execute("INSERT INTO market_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (
            "evt-1", "bybit", "BTCUSDT", "PERPETUAL", "CANDLE", 1798402619999,
            "2026-12-27T20:17:03+00:00", "2026-12-27T20:17:03+00:00",
            "2026-12-27T20:16:59+00:00", "bybit.ws.kline", "a" * 64,
            json.dumps(payload, separators=(",", ":")),
        ))
    from starlette.testclient import TestClient

    token = "t" * 40
    global_token = "g" * 48
    monkeypatch.setenv("ATLAS_READONLY_TOKEN", token)
    app = create_app(api_token=global_token, data_dir=tmp_path)
    denied, _ = request(app, "/api/v1/market-data/ohlcv?symbol=BTCUSDT&timeframe=1m")
    assert denied == 401
    with TestClient(app) as client:
        unauthenticated = client.get("/api/v1/market-data/ohlcv?symbol=BTCUSDT&timeframe=1m")
        assert unauthenticated.status_code == 401
        assert unauthenticated.headers["www-authenticate"] == "Bearer"
        assert unauthenticated.headers["cache-control"] == "no-store"
    global_denied, _ = request(
        app, "/api/v1/market-data/ohlcv?symbol=BTCUSDT&timeframe=1m",
        {"Authorization": "Bearer " + global_token},
    )
    assert global_denied == 401
    status, result = request(
        app, "/api/v1/market-data/ohlcv?symbol=BTCUSDT&timeframe=1m",
        {"Authorization": "Bearer " + token},
    )
    assert status == 200
    assert result["schema"] == "atlas.ohlcv.read.v1"
    assert result["count"] == 1
    assert result["candles"][0]["record_id"] == "evt-1"
    assert result["candles"][0]["open"] == "100.10"
    assert result["candles"][0]["pit_eligible"] is False
    assert result["risk_authorized"] is False
    status, legacy_result = request(
        app, "/api/v1/market-data/ohlcv?symbol=BTCUSDT&timeframe=15m&market_type=UNKNOWN",
        {"Authorization": "Bearer " + token},
    )
    assert status == 200
    assert legacy_result["count"] == 1
    assert legacy_result["candles"][0]["data_origin"] == "LEGACY_OHLCV_STORE"
    assert legacy_result["candles"][0]["pit_eligible"] is False


def test_ohlcv_contract_rejects_invalid_timeframe(tmp_path: Path, monkeypatch):
    token = "z" * 40
    monkeypatch.setenv("ATLAS_READONLY_TOKEN", token)
    status, payload = request(
        create_app(api_token="g" * 48, data_dir=tmp_path),
        "/api/v1/market-data/ohlcv?symbol=BTCUSDT&timeframe=7x",
        {"Authorization": "Bearer " + token},
    )
    assert status == 422
    assert payload["status"] == "INVALID_REQUEST"


def test_ohlcv_endpoint_reads_partitions_and_surfaces_contract_volume_conflicts(tmp_path: Path, monkeypatch):
    import json
    import sqlite3
    from atlas.research.ohlcv_store import OHLCVDatasetStore

    token = "p" * 40
    monkeypatch.setenv("ATLAS_READONLY_TOKEN", token)
    primary = tmp_path / "atlas_market_data.sqlite3"
    archive = tmp_path / "market_data_archive_001.sqlite3"
    OHLCVDatasetStore(primary)
    schema = """CREATE TABLE market_events(
        event_id TEXT PRIMARY KEY, venue TEXT, symbol TEXT, market_type TEXT, kind TEXT,
        exchange_ts_ms INTEGER, received_at TEXT, available_at TEXT, observed_at TEXT,
        source TEXT, raw_payload_hash TEXT, payload_json TEXT)"""
    for path in (primary, archive):
        with sqlite3.connect(path) as db:
            db.execute(schema)
    open_ms = 1798430400000
    base_payload = {
        "schema": "atlas.candle.v1", "interval": "1m",
        "open_time_ms": open_ms, "close_time_ms": open_ms + 59999,
        "open": "100.0", "high": "101.0", "low": "99.0", "close": "100.0",
        "volume_contracts": "2", "turnover_quote": "200", "is_closed": True,
    }
    for path, event_id, payload, received in (
        (primary, "evt-part-1", base_payload, "2026-12-27T20:17:03+00:00"),
        (archive, "evt-part-2", {**base_payload, "high": "102.0", "close": "101.0", "volume_contracts": "3"}, "2026-12-27T20:17:04+00:00"),
    ):
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO market_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (
                event_id, "kucoin", "BTCUSDT", "PERPETUAL", "CANDLE", open_ms + 59999,
                received, received, "2026-12-27T20:16:59+00:00", "kucoin.ws", None,
                json.dumps(payload, separators=(",", ":")),
            ))
    manifest = {
        "schema": "atlas_market_data_partition_manifest_v1",
        "partitions": [
            {"path": str(primary), "read_only_archive": False},
            {"path": str(archive), "read_only_archive": True},
        ],
    }
    (tmp_path / "atlas_market_data_partition_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    app = create_app(api_token="g" * 48, data_dir=tmp_path)
    status, result = request(
        app, "/api/v1/market-data/ohlcv?symbol=BTCUSDT&timeframe=1m&venue=kucoin&market_type=PERPETUAL&limit=10",
        {"Authorization": "Bearer " + token},
    )
    assert status == 200
    assert result["partition_count"] == 2
    assert result["count"] == 2
    assert result["status"] == "DEGRADED"
    assert result["conflicting_identity_groups"] == 1
    assert all(item["identity_conflict"] for item in result["candles"])
    assert all(item["volume_unit"] == "CONTRACTS" for item in result["candles"])
    assert result["candles"][0]["provenance"]["source_event_id_kind"] == "ATLAS_EVENT_ID"
    assert result["candles"][0]["normalized_payload_hash"]
    assert result["candles"][0]["provenance"]["raw_payload_hash"] is None
    assert result["pit_certified"] is False
    assert result["risk_authorized"] is False


def test_ohlcv_contract_degrades_on_missing_raw_hash_and_preserves_unknown_closure(tmp_path: Path, monkeypatch):
    import hashlib
    import json
    import sqlite3
    from atlas.research.ohlcv_store import OHLCVDatasetStore

    db_path = tmp_path / "atlas_market_data.sqlite3"
    OHLCVDatasetStore(db_path)
    payload_json = '{ "close": "100.80", "open_time_ms": 1798402560000, "interval": "1m", "high": "101.20", "low": "99.90", "open": "100.10", "volume_base": "12.345", "turnover_quote": "1244.0" }'
    with sqlite3.connect(db_path) as db:
        db.execute("""CREATE TABLE market_events(
            event_id TEXT PRIMARY KEY, venue TEXT, symbol TEXT, market_type TEXT, kind TEXT,
            exchange_ts_ms INTEGER, received_at TEXT, available_at TEXT, observed_at TEXT,
            source TEXT, raw_payload_hash TEXT, payload_json TEXT)""")
        db.execute("INSERT INTO market_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (
            "evt-no-raw-hash", "bybit", "BTCUSDT", "PERPETUAL", "CANDLE", 1798402619999,
            "2026-12-27T20:17:03+00:00", "2026-12-27T20:17:03+00:00",
            "2026-12-27T20:16:59+00:00", "bybit.rest.public_candles.v1", None, payload_json,
        ))

    token = "q" * 40
    monkeypatch.setenv("ATLAS_READONLY_TOKEN", token)
    status, result = request(
        create_app(api_token="g" * 48, data_dir=tmp_path),
        "/api/v1/market-data/ohlcv?symbol=BTCUSDT&timeframe=1m",
        {"Authorization": "Bearer " + token},
    )
    assert status == 200
    assert result["schema"] == "atlas.ohlcv.read.v1"
    assert result["status"] == "DEGRADED"
    assert result["lineage_ineligible_rows"] == 1
    assert result["unknown_volume_unit_rows"] == 0
    candle = result["candles"][0]
    canonical = json.dumps(json.loads(payload_json), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert candle["normalized_payload_hash"] == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert candle["is_closed"] is None
    assert candle["provenance"]["raw_payload_hash"] is None
    assert candle["provenance"]["evidence_status"] == "INELIGIBLE"
    assert candle["pit_eligible"] is False
    assert result["pit_certified"] is False
    assert result["risk_authorized"] is False
    assert result["execution_authorized"] is False



def test_ohlcv_clock_verification_requires_clock_authority_evidence(tmp_path: Path, monkeypatch):
    import json
    import sqlite3
    from atlas.research.ohlcv_store import OHLCVDatasetStore

    token = "c" * 40
    monkeypatch.setenv("ATLAS_READONLY_TOKEN", token)
    db_path = tmp_path / "atlas_market_data.sqlite3"
    OHLCVDatasetStore(db_path)
    schema = """CREATE TABLE market_events(
        event_id TEXT PRIMARY KEY, venue TEXT, symbol TEXT, market_type TEXT, kind TEXT,
        exchange_ts_ms INTEGER, received_at TEXT, available_at TEXT, observed_at TEXT,
        source TEXT, raw_payload_hash TEXT, payload_json TEXT)"""
    open_ms = 1798430400000
    base = {
        "schema": "atlas.candle.v1", "interval": "1m", "open_time_ms": open_ms,
        "close_time_ms": open_ms + 59999, "open": "100.0", "high": "101.0",
        "low": "99.0", "close": "100.0", "volume_base": "2.0", "is_closed": True,
    }
    rows = [
        ("evt-clock-claim", {**base, "_timestamp_metadata": {
            "clock_sync_status": "SYNCED_RECENTLY", "clock_source": "system_clock",
        }}),
        ("evt-clock-evidence", {**base, "open_time_ms": open_ms + 60000,
            "close_time_ms": open_ms + 119999, "_timestamp_metadata": {
            "clock_sync_status": "SYNCED", "clock_source": "ntp_quorum",
            "clock_authority_evidence_id": "clock-evidence-20261228T0400Z",
            "clock_policy_status": "PASS_FOR_LOCAL_TIMESTAMPING",
        }}),
    ]
    with sqlite3.connect(db_path) as db:
        db.execute(schema)
        for event_id, payload in rows:
            db.execute("INSERT INTO market_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (
                event_id, "bitget", "BTCUSDT", "PERPETUAL", "CANDLE", payload["close_time_ms"],
                "2026-12-28T04:00:02+00:00", "2026-12-28T04:00:02+00:00",
                "2026-12-28T04:00:00+00:00", "bitget.rest.public_candles.v1", "a" * 64,
                json.dumps(payload, separators=(",", ":")),
            ))

    app = create_app(api_token="g" * 48, data_dir=tmp_path)
    status, claimed = request(
        app, "/api/v1/market-data/ohlcv?symbol=BTCUSDT&timeframe=1m&venue=bitget&from=2026-12-28T04:00:00Z&to=2026-12-28T04:01:00Z&limit=1",
        {"Authorization": "Bearer " + token},
    )
    assert status == 200
    assert claimed["clock_unverified_rows"] == 1
    assert claimed["clock_verified_rows"] == 0
    assert claimed["clock_authority_status"] == "UNVERIFIED"
    assert claimed["candles"][0]["clock_verification"]["status"] == "UNVERIFIED"
    assert claimed["candles"][0]["clock_verification"]["verified_for_local_timestamping"] is False
    assert claimed["lineage_ineligible_rows"] == 1
    assert claimed["candles"][0]["pit_eligible"] is False

    status, evidenced = request(
        app, "/api/v1/market-data/ohlcv?symbol=BTCUSDT&timeframe=1m&venue=bitget&from=2026-12-28T04:01:00Z&to=2026-12-28T04:02:00Z&limit=1",
        {"Authorization": "Bearer " + token},
    )
    assert status == 200
    # A caller-supplied evidence ID and policy strings are not proof of journal integrity.
    assert evidenced["clock_unverified_rows"] == 1
    assert evidenced["clock_verified_rows"] == 0
    assert evidenced["clock_authority_status"] == "UNVERIFIED"
    assert evidenced["candles"][0]["clock_verification"]["status"] == "UNVERIFIED"
    assert evidenced["lineage_ineligible_rows"] == 1
    assert evidenced["candles"][0]["provenance"]["evidence_status"] == "INELIGIBLE"
    assert evidenced["candles"][0]["pit_eligible"] is False
