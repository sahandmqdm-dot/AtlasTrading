import hashlib
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import pytest

from atlas.integrations.apex_snapshot import (
    APEXSnapshotError,
    analyze_apex_snapshot,
    build_engine_submission,
    consume_apex_snapshot,
)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _envelope(
    *,
    provider="bybit",
    received_offset_ms=-500,
    candle_count=1,
    source_timestamp_kind_override=None,
    symbol_override=None,
):
    now = datetime.now(UTC)
    as_of = now - timedelta(seconds=3)
    observed = as_of - timedelta(seconds=2)
    available = as_of - timedelta(seconds=1)
    received = as_of + timedelta(milliseconds=received_offset_ms)
    symbol = symbol_override or ("BTC-USDT-SWAP" if provider == "bitget" else "BTCUSDT")
    candles = [
        {
            "timestamp": (as_of - timedelta(minutes=candle_count - index)).isoformat(),
            "symbol": symbol,
            "timeframe": "1m",
            "source": provider,
            "open": str(100 + index),
            "high": str(103 + index),
            "low": str(99 + index),
            "close": str(102 + index),
            "volume": "10",
        }
        for index in range(candle_count)
    ]
    payload = {
        "mark_price": "102.1",
        "index_price": "102.0",
        "funding_rate": "0.0001",
        "open_interest": "5000",
        "candles": candles,
        "risk_tiers": [],
    }
    scope = {
        "provider": provider,
        "symbol": symbol,
        "contract_id": symbol,
        "domain": "CRYPTO_FUTURES",
        "timeframe": "1m",
        "as_of": as_of.isoformat(),
    }
    keys = (
        "mark_price",
        "index_price",
        "funding_rate",
        "open_interest",
        *(f"candles[{index}]" for index in range(candle_count)),
    )
    evidence = []
    inputs = []
    for index, key in enumerate(keys):
        evidence.append(
            {
                "evidence_id": f"ev-{index}",
                "key": key,
                "source": provider,
                "observed_at": observed.isoformat(),
                "available_at": available.isoformat(),
                "received_at": received.isoformat(),
                "timestamp_precision": "ms",
                "source_event_id": f"{provider}:event:{index}",
                "source_timestamp_kind": (
                    source_timestamp_kind_override
                    if source_timestamp_kind_override is not None
                    else "source_row_timestamp"
                    if key.startswith("candles[")
                    else "provider_event_time"
                ),
                "raw_payload_hash": f"{index + 1:064x}",
                "origin": "LIVE_RESPONSE",
            }
        )
        inputs.append(
            {
                "input_id": f"ev-{index}",
                "key": key.split("[", 1)[0],
                "source": provider,
                "observed_at": observed.isoformat(),
                "available_at": available.isoformat(),
            }
        )
    atlas_doc = {
        "schema_version": "atlas.evidence.v2",
        "scope": scope,
        "payload": payload,
        "evidence": evidence,
    }
    source_hash = hashlib.sha256(_canonical(atlas_doc).encode()).hexdigest()
    shared_payload = {
        **payload,
        "_source_manifest": {
            "source_schema": "atlas.evidence.v2",
            "source_content_hash": source_hash,
            "scope": scope,
            "evidence": evidence,
        },
    }
    schema = "apex.shared-market.v1"
    created_at = now
    identity = {
        "schema_version": schema,
        "symbol": symbol,
        "domain": "CRYPTO_FUTURES",
        "timeframe": "1m",
        "as_of": as_of.isoformat(),
        "created_at": created_at.isoformat(),
        "payload": shared_payload,
        "inputs": inputs,
    }
    payload_json = _canonical(shared_payload)
    return {
        "snapshot_id": hashlib.sha256(_canonical(identity).encode()).hexdigest(),
        "symbol": symbol,
        "domain": "CRYPTO_FUTURES",
        "timeframe": "1m",
        "as_of": as_of.isoformat(),
        "created_at": created_at.isoformat(),
        "payload_json": payload_json,
        "inputs": inputs,
        "schema_version": schema,
    }


def test_atlas_consumes_exact_apex_snapshot_as_typed_read_only_inputs():
    snapshot = consume_apex_snapshot(_envelope())
    assert snapshot.symbol == "BTCUSDT"
    assert snapshot.provider == "bybit"
    assert snapshot.mark_price.as_tuple().digits
    assert len(snapshot.candles) == 1
    assert snapshot.candles[0].source_event_id == "bybit:event:4"
    assert len(snapshot.field_provenance) == 4
    assert all(item.pit_eligible for item in snapshot.field_provenance)
    assert {item.source_timestamp_kind for item in snapshot.field_provenance} == {
        "provider_event_time"
    }
    assert snapshot.snapshot_content_hash


def test_atlas_preserves_unknown_source_timestamp_semantics_as_pit_ineligible():
    snapshot = consume_apex_snapshot(_envelope(source_timestamp_kind_override="response_time"))
    assert all(
        item.source_timestamp_kind == "response_time" and not item.pit_eligible
        for item in snapshot.field_provenance
    )


def test_atlas_rejects_symbol_outside_active_futures_universe():
    with pytest.raises(APEXSnapshotError, match="outside the active Atlas futures universe"):
        consume_apex_snapshot(_envelope(symbol_override="DOGEUSDT"))


def test_atlas_rejects_tampered_apex_snapshot_id():
    envelope = _envelope()
    envelope["snapshot_id"] = "0" * 64
    with pytest.raises(APEXSnapshotError, match="identity hash mismatch"):
        consume_apex_snapshot(envelope)


def test_atlas_rejects_receive_after_cutoff():
    with pytest.raises(APEXSnapshotError, match="PIT rules"):
        consume_apex_snapshot(_envelope(received_offset_ms=100))


def test_atlas_rejects_binance_source():
    with pytest.raises(APEXSnapshotError, match="Binance provider is prohibited"):
        consume_apex_snapshot(_envelope(provider="binance_usdm_futures"))


def test_atlas_analysis_pipeline_consumes_only_shared_snapshot(monkeypatch):
    import atlas.analysis.engine as engine

    captured = {}

    def fake_analyze_candles(candles, **kwargs):
        captured["candles"] = candles
        captured["kwargs"] = kwargs
        return "analysis-result"

    monkeypatch.setattr(engine, "analyze_candles", fake_analyze_candles)
    result = analyze_apex_snapshot(_envelope(candle_count=30))

    assert result == "analysis-result"
    assert len(captured["candles"]) == 30
    assert captured["kwargs"]["verified_futures_provider"] == "bybit:linear"
    assert captured["kwargs"]["market_metrics"]["funding_rate"] == pytest.approx(0.0001)
    assert "open_interest_change_pct" not in captured["kwargs"]["market_metrics"]
    assert captured["kwargs"]["now"].tzinfo is not None


def test_atlas_analysis_pipeline_accepts_verified_bitget_usdt_swap(monkeypatch):
    import atlas.analysis.engine as engine

    captured = {}

    def fake_analyze_candles(candles, **kwargs):
        captured["kwargs"] = kwargs
        return "analysis-result"

    monkeypatch.setattr(engine, "analyze_candles", fake_analyze_candles)
    result = analyze_apex_snapshot(_envelope(provider="bitget", candle_count=30))

    assert result == "analysis-result"
    assert captured["kwargs"]["verified_futures_provider"] == "bitget:usdt_futures"


def test_atlas_analysis_pipeline_abstains_on_insufficient_shared_candles():
    with pytest.raises(APEXSnapshotError, match="at least 30 candles"):
        analyze_apex_snapshot(_envelope(candle_count=10))


def isolate_decision_journal(monkeypatch, tmp_path, *, history_id):
    """Send BOTH journal writers to a temp DB; the real runtime journal is never opened.

    The REAL save_snapshot / save_engine_outputs run unchanged (hash chain, append-only
    triggers, integrity checks all active). The temp journal is seeded with one valid,
    hash-chained row with id ``history_id - 1`` so the next genuine append gets exactly
    ``history_id``. A guard on sqlite3.connect fails the test if the real DB is touched.
    """
    import atlas.analysis.decision_history as journal
    import atlas.analysis.engine as engine

    real_db = Path(journal.DEFAULT_DATABASE).resolve()
    test_db = tmp_path / "journal" / "decision_history.sqlite3"
    test_db.parent.mkdir(parents=True, exist_ok=True)
    assert test_db.resolve() != real_db

    real_connect = sqlite3.connect

    def guarded_connect(database, *args, **kwargs):
        try:
            target = Path(str(database)).resolve()
        except (OSError, ValueError):
            target = None
        if target == real_db:
            raise AssertionError("test attempted to open the real runtime decision journal")
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", guarded_connect)

    seed = {
        "id": history_id - 1,
        "symbol": "SEEDUSDT",
        "timeframe": "1m",
        "timestamp": "2026-01-01T00:00:00+00:00",
        "price": 1.0,
        "context_json": "{}",
        "specialists_json": "[]",
        "decision_json": "{}",
        "recorded_at": "2026-01-01T00:00:01+00:00",
    }
    db = sqlite3.connect(str(test_db))
    db.row_factory = sqlite3.Row
    try:
        journal._ensure_schema(db)
        db.execute(
            "INSERT INTO adjudicator_history (id,symbol,timeframe,timestamp,price,context_json,"
            "specialists_json,decision_json,recorded_at,previous_hash,record_hash) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                *(
                    seed[k]
                    for k in (
                        "id",
                        "symbol",
                        "timeframe",
                        "timestamp",
                        "price",
                        "context_json",
                        "specialists_json",
                        "decision_json",
                        "recorded_at",
                    )
                ),
                "",
                journal._canonical_hash(seed, ""),
            ),
        )
        db.commit()
    finally:
        db.close()

    monkeypatch.setattr(engine, "save_snapshot", partial(engine.save_snapshot, database=test_db))
    monkeypatch.setattr(
        engine, "save_engine_outputs", partial(engine.save_engine_outputs, database=test_db)
    )
    return test_db


def test_atlas_runs_real_specialist_pipeline_from_apex_snapshot(monkeypatch, tmp_path):
    isolate_decision_journal(monkeypatch, tmp_path, history_id=9876)
    result = analyze_apex_snapshot(_envelope(candle_count=30))

    assert result.symbol == "BTCUSDT"
    assert result.source == "bybit"
    assert result.data_quality.allowed is True
    assert len(result.agent_results) == 15
    assert result.decision_history_id == 9876
    assert result.final_decision is not None
    assert result.audit is not None


def test_atlas_submission_binds_final_adjudication_to_exact_source_rows(monkeypatch, tmp_path):
    isolate_decision_journal(monkeypatch, tmp_path, history_id=9877)
    envelope = _envelope(candle_count=30)
    shared = consume_apex_snapshot(envelope)
    scan = analyze_apex_snapshot(envelope)
    submission = build_engine_submission(shared, scan)

    assert submission["schema_version"] == "apex.engine-submission.v1"
    assert submission["adapter_schema_version"] == "1.1"
    assert submission["snapshot_id"] == shared.snapshot_id
    assert submission["execution_authorized"] is False
    assert submission["order_routes_available"] is False
    assert submission["proposal"]["input_snapshot_id"] == shared.snapshot_id
    assert len(submission["proposal"]["evidence"]) == 31
    assert len(submission["evidence_provenance"]) == 31
    assert {item["evidence_id"] for item in submission["proposal"]["evidence"]} == {
        item["evidence_id"] for item in submission["evidence_provenance"]
    }
    assert all(
        {"observed_at", "available_at", "received_at"}.issubset(item)
        for item in submission["evidence_provenance"]
    )
    assert all(
        item["origin"] == "LIVE_RESPONSE"
        and item["provenance_verified"] is True
        and item["source_row_key"]
        for item in submission["proposal"]["evidence"]
    )


def test_isolated_journal_is_temp_only_append_only_and_chain_valid(monkeypatch, tmp_path):
    import atlas.analysis.decision_history as journal

    test_db = isolate_decision_journal(monkeypatch, tmp_path, history_id=4321)
    result = analyze_apex_snapshot(_envelope(candle_count=30))
    assert result.decision_history_id == 4321

    # Real integrity checks stay active on the temp journal.
    assert journal.verify_history(test_db) == {
        "valid": True,
        "checked": 2,
        "broken_id": None,
        "reason": "ok",
    }
    db = sqlite3.connect(str(test_db))
    try:
        assert db.execute("SELECT history_id FROM adjudicator_engine_outputs").fetchall() == [
            (4321,)
        ]
        for statement in (
            "UPDATE adjudicator_engine_outputs SET input_sha256='x'",
            "DELETE FROM adjudicator_engine_outputs",
            "UPDATE adjudicator_history SET symbol='X'",
            "DELETE FROM adjudicator_history",
        ):
            with pytest.raises(sqlite3.DatabaseError, match="append-only"):
                db.execute(statement)
    finally:
        db.close()

    # The guard makes any attempt to open the real runtime journal fail loudly.
    with pytest.raises(AssertionError, match="real runtime decision journal"):
        sqlite3.connect(str(journal.DEFAULT_DATABASE))
