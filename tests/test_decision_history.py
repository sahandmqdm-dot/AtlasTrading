import json
from datetime import UTC, datetime

from atlas.agents.base import AgentResult, SignalSide
from atlas.analysis.decision_history import recent_history, save_snapshot
from atlas.analysis.final_adjudicator import adjudicate


def test_history_persists_full_specialist_snapshot_and_final_decision(tmp_path):
    reports = (
        AgentResult("trend_analysis", SignalSide.LONG, 0.75, True, False, ("EMA stack bullish",)),
        AgentResult("technical_analysis", SignalSide.LONG, 0.7, True, False, ("momentum bullish",)),
    )
    final = adjudicate(reports, {"ema_fast": 110, "ema_slow": 100, "momentum_20_pct": 2})
    db = tmp_path / "atlas_history.db"
    history_id = save_snapshot(
        symbol="BTC-USDT-SWAP",
        timeframe="15m",
        timestamp=datetime.now(UTC),
        price=101.2,
        context={"ema_fast": 110, "momentum_20_pct": 2},
        specialists=reports,
        decision=final,
        database=db,
    )
    assert history_id > 0
    rows = recent_history(symbol="BTC-USDT-SWAP", limit=10, database=db)
    assert len(rows) == 1
    assert json.loads(rows[0]["specialists_json"])[0]["agent"] == "trend_analysis"
    saved = json.loads(rows[0]["decision_json"])
    assert saved["side"] == final.side
    assert saved["status"] == final.status
    assert recent_history(symbol="ETH-USDT-SWAP", database=db) == []


def _sample_snapshot(db, price=100.0):
    reports = (
        AgentResult("trend_analysis", SignalSide.LONG, 0.75, True, False, ("trend",)),
        AgentResult("technical_analysis", SignalSide.LONG, 0.7, True, False, ("momentum",)),
    )
    decision = adjudicate(reports, {"ema_fast": 110, "ema_slow": 100})
    return save_snapshot(
        symbol="BTC-USDT-SWAP",
        timeframe="15m",
        timestamp=datetime.now(UTC),
        price=price,
        context={"ema_fast": 110, "ema_slow": 100},
        specialists=reports,
        decision=decision,
        database=db,
    )


def test_hash_chain_verifies_and_append_only_triggers_block_update_delete(tmp_path):
    import sqlite3

    import pytest

    from atlas.analysis.decision_history import verify_history

    db = tmp_path / "hash_chain.db"
    first = _sample_snapshot(db)
    second = _sample_snapshot(db, price=101.0)
    report = verify_history(db)
    assert first == 1 and second == 2
    assert report == {"valid": True, "checked": 2, "broken_id": None, "reason": "ok"}

    conn = sqlite3.connect(db)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE adjudicator_history SET price=999 WHERE id=1")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM adjudicator_history WHERE id=1")
    conn.close()


def test_hash_chain_verification_detects_manual_tampering(tmp_path):
    import sqlite3

    from atlas.analysis.decision_history import verify_history

    db = tmp_path / "tampered.db"
    _sample_snapshot(db)
    conn = sqlite3.connect(db)
    conn.execute("DROP TRIGGER adjudicator_history_no_update")
    conn.execute("UPDATE adjudicator_history SET price=999 WHERE id=1")
    conn.commit()
    conn.close()
    report = verify_history(db)
    assert report["valid"] is False
    assert report["broken_id"] == 1
    assert report["reason"] == "record_hash_mismatch"


def test_legacy_archive_is_backfilled_on_next_save_and_verifies(tmp_path):
    import sqlite3

    from atlas.analysis.decision_history import verify_history

    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    conn.execute(
        """CREATE TABLE adjudicator_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL,
        timeframe TEXT NOT NULL, timestamp TEXT NOT NULL, price REAL NOT NULL,
        context_json TEXT NOT NULL, specialists_json TEXT NOT NULL,
        decision_json TEXT NOT NULL, recorded_at TEXT NOT NULL)"""
    )
    conn.execute(
        """INSERT INTO adjudicator_history
        (symbol,timeframe,timestamp,price,context_json,specialists_json,decision_json,recorded_at)
        VALUES(?,?,?,?,?,?,?,?)""",
        (
            "BTC-USDT-SWAP",
            "15m",
            datetime.now(UTC).isoformat(),
            99.5,
            "{}",
            "[]",
            "{}",
            datetime.now(UTC).isoformat(),
        ),
    )
    conn.commit()
    conn.close()
    assert verify_history(db)["reason"] == "not_initialized"

    _sample_snapshot(db, price=100.0)
    report = verify_history(db)
    assert report["valid"] is True
    assert report["checked"] == 2


def test_append_is_rejected_when_existing_journal_is_tampered(tmp_path):
    import sqlite3

    import pytest

    from atlas.analysis.decision_history import verify_history

    db = tmp_path / "tampered_append.db"
    _sample_snapshot(db)
    conn = sqlite3.connect(db)
    conn.execute("DROP TRIGGER adjudicator_history_no_update")
    conn.execute("UPDATE adjudicator_history SET price=999 WHERE id=1")
    conn.commit()
    conn.close()

    with pytest.raises(ValueError, match="integrity failure.*append rejected"):
        _sample_snapshot(db, price=101.0)
    report = verify_history(db)
    assert report["valid"] is False
    assert report["checked"] == 0
    assert report["broken_id"] == 1


def test_history_persists_per_specialist_execution_telemetry_in_hash_chain(tmp_path):
    import pytest

    from atlas.analysis.decision_history import verify_history

    reports = (
        AgentResult("trend_analysis", SignalSide.LONG, 0.75, True, False, ("trend",)),
        AgentResult("technical_analysis", SignalSide.HOLD, 0.0, False, False, ("missing",)),
    )
    decision = adjudicate(reports, {"ema_fast": 110, "ema_slow": 100})
    db = tmp_path / "telemetry.db"
    timings = {"trend_analysis": 1.25, "technical_analysis": 0.0}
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
    rows = recent_history(database=db)
    saved = json.loads(rows[0]["specialists_json"])
    assert {item["agent"]: item["execution_ms"] for item in saved} == timings
    assert verify_history(db)["valid"] is True
    with pytest.raises(ValueError, match="exactly match"):
        save_snapshot(
            symbol="BTC-USDT-SWAP",
            timeframe="1m",
            timestamp=datetime.now(UTC),
            price=100.0,
            context={},
            specialists=reports,
            decision=decision,
            specialist_execution_ms={"trend_analysis": 1.0},
            database=db,
        )
    with pytest.raises(ValueError, match="invalid specialist execution"):
        save_snapshot(
            symbol="BTC-USDT-SWAP",
            timeframe="1m",
            timestamp=datetime.now(UTC),
            price=100.0,
            context={},
            specialists=reports,
            decision=decision,
            specialist_execution_ms={"trend_analysis": float("nan"), "technical_analysis": 1.0},
            database=db,
        )
