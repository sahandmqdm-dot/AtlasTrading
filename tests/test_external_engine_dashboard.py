import json
import sqlite3
import time
from datetime import UTC, datetime, timedelta

import atlas_nicegui_dashboard as dashboard


def test_apex_journal_is_read_separately_and_demo_evidence_is_preserved(tmp_path, monkeypatch):
    db = tmp_path / "apex.sqlite3"
    agents = [
        {
            "agent_id": f"agent_{i}",
            "action": "LONG",
            "confidence": 0.6,
            "family": "TREND",
            "evidence": [{"source": "DEMO_ONLY"}],
            "rationale": "fixture",
            "abstain_reason": None,
        }
        for i in range(15)
    ]
    payload = {
        "confidence": 0.61,
        "agent_results": agents,
        "risk": {"allowed": True, "reason": "PAPER_RISK_GATE_PASS"},
    }
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE decisions (run_id TEXT PRIMARY KEY, symbol TEXT, action TEXT, created_at TEXT, payload TEXT)"
    )
    con.execute(
        "INSERT INTO decisions VALUES (?,?,?,?,?)",
        (
            "run-1",
            "XAUUSD",
            "LONG",
            (datetime.now(UTC) - timedelta(days=2)).isoformat(),
            json.dumps(payload),
        ),
    )
    con.commit()
    con.close()
    monkeypatch.setattr(dashboard, "APEX_DB", db)

    result = dashboard._apex_engine_summary()
    assert result["state"] == "AVAILABLE"
    assert result["latest"]["symbol"] == "XAUUSD"
    assert result["latest"]["risk_allowed"] is True
    assert result["latest"]["execution_authorized"] is False
    assert result["latest"]["evidence_sources"] == "DEMO_ONLY"
    assert result["linkage_status"] == "UNLINKED_NO_SNAPSHOT_ID"
    assert len(result["agents"]) == 15


def test_chartanalyzer_quantiles_are_not_mislabeled_as_trade_targets(tmp_path, monkeypatch):
    db = tmp_path / "chartanalyzer.db"
    con = sqlite3.connect(db)
    con.execute(
        """CREATE TABLE predictions (
            id INTEGER PRIMARY KEY, key TEXT, tf TEXT, bar INTEGER, horizon_h REAL,
            last REAL, p_up REAL, q10 REAL, q50 REAL, q90 REAL, t_eff REAL,
            verdict TEXT, score REAL, gate TEXT, plan TEXT, extra TEXT,
            created REAL, status TEXT, outcome REAL
        )"""
    )
    con.execute(
        "INSERT INTO predictions VALUES (1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "ramzinex:ETHIRR",
            "12h",
            1000,
            168.0,
            100.0,
            0.485,
            90.0,
            100.0,
            110.0,
            1.17,
            "Neutral",
            -0.046,
            "NO_TRADE",
            json.dumps({"action": "No long setup"}),
            json.dumps(
                {
                    "decision_action": "NO_TRADE",
                    "market_type": "spot",
                    "adaptive_calibration": {"status": "learning_warmup", "samples": 0},
                }
            ),
            time.time() - 7200,
            "pending",
            None,
        ),
    )
    con.commit()
    con.close()
    monkeypatch.setattr(dashboard, "CHARTANALYZER_DB", db)

    result = dashboard._chartanalyzer_engine_summary()
    assert result["state"] == "AVAILABLE"
    assert result["latest"]["verdict"] == "Neutral"
    assert result["latest"]["gate"] == "NO_TRADE"
    assert result["latest"]["p_up"] == 0.485
    assert result["latest"]["p_up_calibration"] == "learning_warmup"
    assert result["latest"]["p_up_samples"] == 0
    assert result["latest"]["market_type"] == "spot"
    assert result["latest"]["has_brackets"] is False
    assert result["latest"]["has_futures_scenarios"] is False
    assert result["futures_scenarios_persisted"] == 0
    assert result["linkage_status"] == "UNLINKED_NO_SNAPSHOT_ID"


def test_unified_engine_summary_deduplicates_sources_and_exposes_fail_closed_rows():
    decisions = {
        "records": [
            {
                "symbol": "BTC-USDT-SWAP",
                "timeframe": "1m",
                "status": "DECIDED",
                "side": "LONG",
                "confidence": 0.81,
                "freshness": "FRESH",
                "snapshot_id": None,
                "available_at": None,
                "expires_at": None,
                "context": {"market_type": "perpetual", "horizon_hours": 2},
                "engine_output": None,
                "engine_output_status": "NOT_PERSISTED",
            }
        ],
    }
    chart_latest = {
        "key": "okx:BTC-USDT-SWAP",
        "timeframe": "1m",
        "market_type": "perpetual",
        "horizon_h": 2,
        "gate": "LONG",
        "p_up": 0.71,
        "plan": {"entry": 100.0, "stop": 98.0, "t1": 104.0, "t2": 106.0},
        "p_up_calibration": "calibrated",
        "p_up_samples": 500,
    }
    chart_older = {**chart_latest, "plan": {"entry": 99.0, "stop": 97.0, "t1": 103.0, "t2": 105.0}}
    result = dashboard._unified_engine_summary(
        decisions,
        {"rows": []},
        {"rows": [chart_latest, chart_older]},
    )

    assert result["source_observations"] == 2  # one Atlas + newest ChartAnalyzer row
    assert result["groups"] == 1
    assert result["ready_groups"] == 0
    assert len(result["decision_rows"]) == 1
    row = result["decision_rows"][0]
    assert row["status"] == "UNLINKED"
    assert row["side"] is None
    assert row["entry"] is None
    assert row["stop_loss"] is None
    assert row["tp1"] is None
    assert row["tp2"] is None
    assert row["risk_authorized"] is False
    assert row["execution_authorized"] is False
