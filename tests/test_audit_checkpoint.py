import json
from datetime import UTC, datetime

import pytest

from atlas.agents.base import AgentResult, SignalSide
from atlas.analysis.audit_checkpoint import create_checkpoint, verify_checkpoints
from atlas.analysis.decision_history import save_snapshot
from atlas.analysis.final_adjudicator import adjudicate


def _snapshot(db):
    reports = (
        AgentResult("trend_analysis", SignalSide.LONG, 0.75, True, False, ("trend",)),
        AgentResult("technical_analysis", SignalSide.LONG, 0.7, True, False, ("momentum",)),
    )
    decision = adjudicate(reports, {"ema_fast": 110, "ema_slow": 100})
    return save_snapshot(
        symbol="BTC-USDT-SWAP",
        timeframe="15m",
        timestamp=datetime.now(UTC),
        price=100.0,
        context={"ema_fast": 110},
        specialists=reports,
        decision=decision,
        database=db,
    )


def test_checkpoint_append_and_chain_verification(tmp_path):
    db = tmp_path / "journal.db"
    cp = tmp_path / "audit.jsonl"
    _snapshot(db)
    first = create_checkpoint(journal_db=db, checkpoint_file=cp)
    _snapshot(db)
    second = create_checkpoint(journal_db=db, checkpoint_file=cp)
    assert first["journal_records"] == 1
    assert second["journal_records"] == 2
    assert second["previous_checkpoint_hash"] == first["checkpoint_hash"]
    assert verify_checkpoints(cp)["valid"] is True
    assert verify_checkpoints(cp)["checked"] == 2


def test_checkpoint_chain_tamper_detected(tmp_path):
    db = tmp_path / "journal.db"
    cp = tmp_path / "audit.jsonl"
    _snapshot(db)
    create_checkpoint(journal_db=db, checkpoint_file=cp)
    record = json.loads(cp.read_text(encoding="utf-8"))
    record["journal_records"] = 999
    cp.write_text(json.dumps(record) + "\n", encoding="utf-8")
    result = verify_checkpoints(cp)
    assert result["valid"] is False
    assert result["reason"] == "record_hash_mismatch"
    with pytest.raises(ValueError, match="checkpoint chain integrity failure"):
        create_checkpoint(journal_db=db, checkpoint_file=cp)


def test_checkpoint_refuses_tampered_journal(tmp_path):
    db = tmp_path / "journal.db"
    cp = tmp_path / "audit.jsonl"
    _snapshot(db)
    import sqlite3

    connection = sqlite3.connect(db)
    connection.execute("DROP TRIGGER adjudicator_history_no_update")
    connection.execute("UPDATE adjudicator_history SET price=123 WHERE id=1")
    connection.commit()
    connection.close()
    with pytest.raises(ValueError, match="journal integrity check failed"):
        create_checkpoint(journal_db=db, checkpoint_file=cp)
    assert not cp.exists()
