from datetime import datetime, timezone

from atlas.analysis.unified_decision import build_unified_decision


NOW = datetime(2026, 12, 19, 20, 0, tzinfo=timezone.utc)


def _evidence(source, direction="LONG", **overrides):
    row = {
        "source": source,
        "symbol": "BTC-USDT-SWAP",
        "timeframe": "15m",
        "market_type": "perpetual",
        "horizon": "2h",
        "direction": direction,
        "snapshot_id": "snap-001",
        "available_at": "2026-12-19T19:55:00+00:00",
        "expires_at": "2026-12-19T20:15:00+00:00",
        "freshness": "FRESH",
        "lineage_verified": True,
    }
    row.update(overrides)
    return row


def test_missing_snapshot_fails_closed_without_side_or_bracket():
    result = build_unified_decision([
        _evidence("atlas", snapshot_id=None),
        _evidence("apex", snapshot_id=None),
    ], now=NOW)
    assert result["status"] == "UNLINKED"
    assert result["side"] is None
    assert result["entry"] is None
    assert result["execution_authorized"] is False


def test_two_engines_same_snapshot_can_confirm_direction_and_copy_primary_bracket():
    atlas = _evidence(
        "atlas", entry=100.0, stop_loss=98.0, take_profit_1=102.0, take_profit_2=104.0
    )
    apex = _evidence("apex")
    result = build_unified_decision([atlas, apex], now=NOW)
    assert result["status"] == "UNIFIED_LONG"
    assert result["side"] == "LONG"
    assert result["entry"] == 100.0
    assert result["stop_loss"] == 98.0
    assert result["take_profit_1"] == 102.0
    assert result["take_profit_2"] == 104.0
    assert result["bracket_status"] == "PRIMARY_BRACKET_PERSISTED_AND_VALID"
    assert result["risk_authorized"] is False
    assert result["execution_authorized"] is False


def test_direction_conflict_never_emits_bracket():
    result = build_unified_decision([
        _evidence("atlas", entry=100.0, stop_loss=98.0, take_profit_1=102.0, take_profit_2=104.0),
        _evidence("apex", direction="SHORT"),
    ], now=NOW)
    assert result["status"] == "CONFLICT"
    assert result["side"] is None
    assert result["entry"] is None


def test_stale_source_blocks_consensus():
    result = build_unified_decision([
        _evidence("atlas"),
        _evidence("apex", freshness="STALE"),
    ], now=NOW)
    assert result["status"] == "STALE"
    assert result["side"] is None


def test_different_instruments_cannot_be_fused():
    result = build_unified_decision([
        _evidence("atlas"),
        _evidence("apex", symbol="ETH-USDT-SWAP"),
    ], now=NOW)
    assert result["status"] == "NOT_COMPARABLE"


def test_unverified_lineage_and_missing_expiry_block_consensus():
    result = build_unified_decision([
        _evidence("atlas", lineage_verified=False),
        _evidence("apex", expires_at=None),
    ], now=NOW)
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["side"] is None


def test_dashboard_unified_engine_keeps_unlinked_sources_separate_and_fails_closed():
    import atlas_nicegui_dashboard as dashboard

    decisions = {
        "records": [{
            "symbol": "BTC-USDT-SWAP", "timeframe": "15m", "status": "DECIDED",
            "side": "LONG", "confidence": 0.7, "context": {},
            "engine_output": None, "engine_output_status": "NOT_PERSISTED",
            "freshness": "STALE",
        }]
    }
    apex = {"rows": [{
        "symbol": "XAUUSD", "action": "LONG", "confidence": 0.6,
        "freshness": "STALE", "snapshot_id": None, "risk_allowed": True,
    }]}
    chart = {"rows": [{
        "key": "ramzinex:ETHIRR", "timeframe": "1h", "horizon_h": 24,
        "gate": "NO_TRADE", "p_up": 0.61, "market_type": "spot",
        "snapshot_id": None, "age_hours": 20,
        "plan": {"entry": [100.0, 101.0], "stop": 95.0, "t1": 110.0, "t2": 120.0},
        "p_up_calibration": "learning_warmup", "p_up_samples": 0,
    }]}
    result = dashboard._unified_engine_summary(decisions, apex, chart)
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["ready_groups"] == 0
    assert result["risk_authorized"] is False
    assert result["execution_authorized"] is False
    assert {row["unified_status"] for row in result["evidence_rows"]} == {"UNLINKED", "NOT_COMPARABLE"}
    chart_row = next(row for row in result["evidence_rows"] if row["source"] == "ChartAnalyzer")
    assert chart_row["direction"] == "NO_TRADE"
    assert chart_row["confidence"] is None
    assert chart_row["forecast_p_up"] == 0.61
    assert chart_row["entry"] is None
    assert chart_row["stop_loss"] is None
    assert chart_row["tp1"] is None
    assert chart_row["tp2"] is None



def test_missing_horizon_or_unknown_market_type_blocks_fusion():
    missing_horizon = build_unified_decision([
        _evidence("atlas", horizon=None),
        _evidence("apex", horizon=None),
    ], now=NOW)
    assert missing_horizon["status"] == "NOT_COMPARABLE"
    assert missing_horizon["side"] is None

    unknown_market = build_unified_decision([
        _evidence("atlas", market_type="unknown"),
        _evidence("apex", market_type="unknown"),
    ], now=NOW)
    assert unknown_market["status"] == "NOT_COMPARABLE"
    assert unknown_market["side"] is None


def test_clock_ingestion_gate_uses_authoritative_api_block_reason(monkeypatch):
    import io
    import json
    from urllib.error import HTTPError

    import atlas_nicegui_dashboard as dashboard

    payload = {
        "status": "BLOCKED",
        "timestamp_ingestion_allowed": False,
        "cycle_age_seconds": 18.0,
        "reasons": ["CLOCK_AUTHORITY_STABILITY_QUORUM_PENDING"],
    }

    class FakeOpener:
        def open(self, request, timeout):
            assert request.full_url.endswith("/clock-authority/ingestion-gate")
            assert timeout == 1.5
            raise HTTPError(
                request.full_url, 503, "blocked", {}, io.BytesIO(json.dumps(payload).encode())
            )

    monkeypatch.setattr(dashboard, "build_opener", lambda *args, **kwargs: FakeOpener())
    result = dashboard._clock_ingestion_gate_status()
    assert result["status"] == "BLOCKED"
    assert result["http_status"] == 503
    assert result["timestamp_ingestion_allowed"] is False
    assert result["reasons"] == ["CLOCK_AUTHORITY_STABILITY_QUORUM_PENDING"]



def test_atlas_15_is_the_primary_bracket_source_in_dashboard_contract():
    atlas = _evidence(
        "atlas-15", entry=100.0, stop_loss=98.0,
        take_profit_1=102.0, take_profit_2=104.0,
    )
    chart = _evidence("chartanalyzer")
    result = build_unified_decision([atlas, chart], primary_source="atlas-15", now=NOW)
    assert result["status"] == "UNIFIED_LONG"
    assert result["bracket_status"] == "PRIMARY_BRACKET_PERSISTED_AND_VALID"
    assert (result["entry"], result["stop_loss"], result["take_profit_1"], result["take_profit_2"]) == (100.0, 98.0, 102.0, 104.0)
