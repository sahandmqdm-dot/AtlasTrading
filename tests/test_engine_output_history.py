import json
import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from atlas.analysis.decision_history import save_engine_outputs


def _history_db(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE adjudicator_history (id INTEGER PRIMARY KEY, symbol TEXT)")
    con.execute("INSERT INTO adjudicator_history VALUES (1,'BTCIRT')")
    con.commit()
    con.close()


def _outputs():
    signal = SimpleNamespace(
        symbol="BTCIRT",
        timeframe="5m",
        timestamp=datetime.now(UTC),
        direction="LONG",
        confidence=0.73,
        entry_price=100.0,
        stop_loss=98.0,
        take_profit=104.0,
        reasons=("EMA confirmation",),
        valid=True,
    )
    plan = lambda side, stop, tp1, tp2: SimpleNamespace(
        side=side,
        entry=100.0,
        stop_loss=stop,
        take_profit_1=tp1,
        take_profit_2=tp2,
        atr=1.0,
        stop_distance=2.0,
        stop_distance_pct=2.0,
        reward_risk=2.0,
        notional=100.0,
        quantity=1.0,
        risk_quote=2.0,
        status="SCENARIO_ONLY",
        setup_name="ATR bracket",
        conditions=("No order is generated",),
    )
    scenarios = SimpleNamespace(
        long=plan("LONG", 98.0, 102.0, 104.0),
        short=plan("SHORT", 102.0, 98.0, 96.0),
        setup_status="NO_SETUP",
        setup_name="No confirmed setup",
        candidate=None,
        diagnostics=("Both sides are scenario calculations only",),
    )
    return signal, scenarios


def test_engine_outputs_are_linked_append_only_and_idempotent(tmp_path):
    db = tmp_path / "decision_history.sqlite3"
    _history_db(db)
    signal, scenarios = _outputs()
    kwargs = dict(
        history_id=1,
        analysis_run_id="run-001",
        input_sha256="a" * 64,
        output_sha256="b" * 64,
        directional_signal=signal,
        scenarios=scenarios,
        database=db,
    )
    assert save_engine_outputs(**kwargs) == 1
    assert save_engine_outputs(**kwargs) == 1

    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    row = con.execute("SELECT * FROM adjudicator_engine_outputs").fetchone()
    directional = json.loads(row["directional_json"])
    plan = json.loads(row["scenarios_json"])
    assert directional["direction"] == "LONG"
    assert directional["entry_price"] == 100.0
    assert plan["long"]["take_profit_1"] == 102.0
    assert plan["long"]["take_profit_2"] == 104.0
    assert plan["short"]["side"] == "SHORT"
    assert plan["kind"] == "NON_AUTHORIZING_SCENARIO_PLANS"
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(
            "UPDATE adjudicator_engine_outputs SET output_sha256=? WHERE history_id=1", ("c" * 64,)
        )
    con.close()


def test_engine_outputs_reject_missing_history_and_conflicting_replay(tmp_path):
    db = tmp_path / "decision_history.sqlite3"
    _history_db(db)
    signal, scenarios = _outputs()
    base = dict(
        history_id=1,
        analysis_run_id="run-001",
        input_sha256="a" * 64,
        output_sha256="b" * 64,
        directional_signal=signal,
        scenarios=scenarios,
        database=db,
    )
    with pytest.raises(ValueError, match="does not exist"):
        save_engine_outputs(**{**base, "history_id": 2})
    save_engine_outputs(**base)
    with pytest.raises(ValueError, match="conflicting engine output"):
        save_engine_outputs(**{**base, "output_sha256": "c" * 64})
