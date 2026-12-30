import sqlite3
from datetime import UTC

import atlas_nicegui_dashboard as dashboard


def test_clock_database_uses_active_atlas_runtime_journal():
    assert dashboard.CLOCK_DB == dashboard.ROOT / "runtime" / "clock_authority.sqlite3"


def _make_pit_db(path):
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE candles (
            venue_id TEXT, symbol TEXT, resolution TEXT, timestamp_s INTEGER,
            received_at_ms INTEGER,
            PRIMARY KEY (venue_id, symbol, resolution, timestamp_s)
        );
        CREATE TABLE candle_source_lineage (
            venue_id TEXT, symbol TEXT, resolution TEXT, timestamp_s INTEGER,
            origin TEXT, first_observed_at_ms INTEGER,
            PRIMARY KEY (venue_id, symbol, resolution, timestamp_s)
        );
        """
    )
    rows = [
        # First observation is after candle close: PIT-proven.
        ("BTCIRT", "1", 1000, "LIVE_RESPONSE", 1_060_000, 1_060_000),
        # First observation is before candle close: cannot prove final-bar availability.
        ("BTCIRT", "1", 1060, "LIVE_RESPONSE", 1_110_000, 1_110_000),
        # Backfill is never PIT eligible, even if observed after close.
        ("BTCIRT", "1", 1120, "BACKFILL", 1_180_000, 1_180_000),
    ]
    for symbol, resolution, ts, origin, observed, received in rows:
        con.execute(
            "INSERT INTO candles VALUES ('nobitex', ?, ?, ?, ?)",
            (symbol, resolution, ts, received),
        )
        con.execute(
            "INSERT INTO candle_source_lineage VALUES ('nobitex', ?, ?, ?, ?, ?)",
            (symbol, resolution, ts, origin, observed),
        )
    con.commit()
    con.close()


def test_resolution_mapping_uses_database_native_values():
    assert dashboard.RESOLUTIONS == {"1": 60, "5": 300, "15": 900}


def test_pit_is_strict_and_excludes_backfill(tmp_path):
    db = tmp_path / "pit.sqlite3"
    _make_pit_db(db)
    original = dashboard.DB
    try:
        # The series helper only needs an open SQLite connection and the two tables.
        con = sqlite3.connect(db)
        con.row_factory = sqlite3.Row
        rows = dashboard._series_snapshot(con, now_s=605_800)
        con.close()
    finally:
        dashboard.DB = original

    btc_1m = next(row for row in rows if row["symbol"] == "BTCIRT" and row["resolution"] == "1m")
    assert btc_1m["stored"] == 3
    assert btc_1m["backfill"] == 1
    assert btc_1m["pit_proven"] == 1


def test_database_connection_is_read_only(tmp_path):
    db = tmp_path / "readonly.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE sample (value INTEGER)")
    con.commit()
    con.close()

    ro = dashboard._connect(db)
    try:
        assert ro.execute("PRAGMA query_only").fetchone()[0] == 1
        try:
            ro.execute("INSERT INTO sample VALUES (1)")
        except sqlite3.OperationalError:
            pass
        else:
            raise AssertionError("read-only connection accepted a write")
    finally:
        ro.close()


def test_collector_status_reads_powershell_utf8_bom(tmp_path, monkeypatch):
    status = tmp_path / "watchdog.json"
    status.write_text(
        '{"state":"RUNNING_UNVERIFIED","worker_count":1,"worker_pids":[8472]}', encoding="utf-8-sig"
    )
    monkeypatch.setattr(dashboard, "COLLECTOR_STATUS", status)
    result = dashboard._collector_status()
    assert result["state"] == "RUNNING_UNVERIFIED"
    assert result["worker_pids"] == [8472]


def test_quality_summary_uses_bounded_recent_samples(tmp_path, monkeypatch):
    db = tmp_path / "quality.sqlite3"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE quality_reports (
            id INTEGER PRIMARY KEY, symbol TEXT, assessed_at_ms INTEGER,
            healthy INTEGER, issues_json TEXT, risk_authorized INTEGER
        );
        CREATE TABLE collection_errors (
            id INTEGER PRIMARY KEY, feed TEXT, error_type TEXT,
            message TEXT, occurred_at_ms INTEGER
        );
        """
    )
    for i in range(1, 6):
        con.execute(
            "INSERT INTO quality_reports VALUES (?, ?, ?, ?, ?, ?)",
            (
                i,
                "BTCIRT" if i % 2 else "ETHIRT",
                i * 1000,
                0 if i >= 4 else 1,
                '{"issues":["ORDERBOOK_STALE"]}' if i >= 4 else '{"issues":[]}',
                0,
            ),
        )
    for i in range(1, 5):
        con.execute(
            "INSERT INTO collection_errors VALUES (?, ?, ?, ?, ?)",
            (i, "trades", "NetworkError", "timeout", i * 1000),
        )
    con.commit()
    plan = con.execute(
        "EXPLAIN QUERY PLAN SELECT id FROM quality_reports ORDER BY id DESC LIMIT ?", (2,)
    ).fetchall()
    assert not any("USE TEMP B-TREE" in str(row) for row in plan)
    con.close()

    monkeypatch.setattr(dashboard, "QUALITY_SAMPLE_LIMIT", 2)
    monkeypatch.setattr(dashboard, "ERROR_SAMPLE_LIMIT", 2)
    monkeypatch.setattr(dashboard, "_quality_cache", {"at": 0.0, "data": None})
    ro = dashboard._connect(db)
    try:
        result = dashboard._quality_summary(ro)
    finally:
        ro.close()
    assert result["quality_rows_sampled"] == 2
    assert result["unhealthy"] == 2
    assert result["errors"]["total"] == 2
    assert result["causes"] == [{"issue": "ORDERBOOK_STALE", "occurrences": 2}]


def _write_decision_fixture(path, *, roster_size=15):
    import json
    from datetime import datetime

    agents = [
        {
            "agent": name,
            "side": "LONG" if i < 2 else "HOLD",
            "score": 0.7 if i < 2 else 0.0,
            "eligible": i < 2,
            "veto": False,
            "reasons": ["fixture evidence"],
            "execution_ms": 1.2,
        }
        for i, name in enumerate(dashboard.EXPECTED_AGENTS[:roster_size])
    ]
    con = sqlite3.connect(path)
    con.execute(
        """CREATE TABLE adjudicator_history (
            id INTEGER PRIMARY KEY, symbol TEXT, timeframe TEXT, timestamp TEXT, price REAL,
            context_json TEXT, specialists_json TEXT, decision_json TEXT, recorded_at TEXT
        )"""
    )
    stamp = datetime.now(UTC).isoformat()
    con.execute(
        "INSERT INTO adjudicator_history VALUES (1,?,?,?,?,?,?,?,?)",
        (
            "BTCIRT",
            "1m",
            stamp,
            100.0,
            json.dumps(
                {
                    "rsi": 55.0,
                    "audit_run_id": "run-fixture",
                    "audit_input_sha256": "a" * 64,
                    "audit_output_sha256": "b" * 64,
                }
            ),
            json.dumps(agents),
            json.dumps({"side": "LONG", "status": "RESEARCH_ONLY", "confidence": 0.7}),
            stamp,
        ),
    )
    con.commit()
    con.close()


def test_unified_view_reads_real_agent_roster_without_inventing_brackets(tmp_path, monkeypatch):
    decision_db = tmp_path / "decisions.sqlite3"
    signal_db = tmp_path / "signals.sqlite3"
    _write_decision_fixture(decision_db)
    con = sqlite3.connect(signal_db)
    con.executescript(
        """
        CREATE TABLE signals (
            id INTEGER PRIMARY KEY, symbol TEXT, timeframe TEXT, side TEXT, signal_ts INTEGER,
            entry REAL, stop REAL, target REAL, score REAL, provider TEXT, status TEXT
        );
        CREATE TABLE signal_targets (
            id INTEGER PRIMARY KEY, signal_id INTEGER, target_key TEXT, target_price REAL
        );
        """
    )
    con.commit()
    con.close()
    monkeypatch.setattr(dashboard, "DECISION_DB", decision_db)
    monkeypatch.setattr(dashboard, "SIGNAL_DB", signal_db)

    result = dashboard._unified_decision_view()
    assert len(result["records"]) == 1
    latest = result["latest"]
    assert latest["roster_valid"] is True
    assert latest["agent_count"] == 15
    assert latest["long_votes"] == 2
    assert latest["side"] == "LONG"
    assert latest["freshness"] == "FRESH"
    assert result["signals"] == []
    assert result["brackets_status"] == "NO_PERSISTED_ENGINE_OR_SIGNAL_OUTPUTS"
    assert result["linkage_status"] == "UNLINKED_NO_SHARED_SNAPSHOT_ID"
    assert result["latest"]["engine_output_status"] == "NOT_PERSISTED"


def test_unified_view_marks_incomplete_agent_roster(tmp_path, monkeypatch):
    decision_db = tmp_path / "partial.sqlite3"
    signal_db = tmp_path / "empty-signals.sqlite3"
    _write_decision_fixture(decision_db, roster_size=14)
    con = sqlite3.connect(signal_db)
    con.executescript(
        "CREATE TABLE signals (id INTEGER PRIMARY KEY, symbol TEXT, timeframe TEXT, side TEXT, signal_ts INTEGER, entry REAL, stop REAL, target REAL, score REAL, provider TEXT, status TEXT); CREATE TABLE signal_targets (id INTEGER PRIMARY KEY, signal_id INTEGER, target_key TEXT, target_price REAL);"
    )
    con.commit()
    con.close()
    monkeypatch.setattr(dashboard, "DECISION_DB", decision_db)
    monkeypatch.setattr(dashboard, "SIGNAL_DB", signal_db)
    result = dashboard._unified_decision_view()
    assert result["latest"]["roster_valid"] is False
    assert result["latest"]["status"] == "INCOMPLETE_ROSTER"


def test_signal_journal_targets_are_read_as_persisted_records(tmp_path, monkeypatch):
    decision_db = tmp_path / "empty-decisions.sqlite3"
    signal_db = tmp_path / "signals-with-targets.sqlite3"
    con = sqlite3.connect(decision_db)
    con.execute(
        "CREATE TABLE adjudicator_history (id INTEGER PRIMARY KEY, symbol TEXT, timeframe TEXT, timestamp TEXT, price REAL, context_json TEXT, specialists_json TEXT, decision_json TEXT, recorded_at TEXT)"
    )
    con.commit()
    con.close()
    con = sqlite3.connect(signal_db)
    con.executescript(
        """
        CREATE TABLE signals (
            id INTEGER PRIMARY KEY, symbol TEXT, timeframe TEXT, side TEXT, signal_ts INTEGER,
            entry REAL, stop REAL, target REAL, score REAL, provider TEXT, status TEXT
        );
        CREATE TABLE signal_targets (
            id INTEGER PRIMARY KEY, signal_id INTEGER, target_key TEXT, target_price REAL
        );
        INSERT INTO signals VALUES (1,'BTCIRT','5m','LONG',1000000,100,98,104,0.72,'test-provider','OPEN');
        INSERT INTO signal_targets VALUES (1,1,'TP1',104);
        INSERT INTO signal_targets VALUES (2,1,'TP2',108);
        """
    )
    con.commit()
    con.close()
    monkeypatch.setattr(dashboard, "DECISION_DB", decision_db)
    monkeypatch.setattr(dashboard, "SIGNAL_DB", signal_db)

    result = dashboard._unified_decision_view()
    assert len(result["signals"]) == 1
    signal = result["signals"][0]
    assert (signal["entry"], signal["stop"]) == (100.0, 98.0)
    assert signal["targets"] == [{"key": "TP1", "price": 104.0}, {"key": "TP2", "price": 108.0}]
    assert result["brackets_status"] == "SIGNAL_JOURNAL_ONLY"
    assert result["linkage_status"] == "UNLINKED_NO_SHARED_SNAPSHOT_ID"


def test_unified_view_loads_hash_verified_directional_and_scenario_outputs(tmp_path, monkeypatch):
    import hashlib
    import json
    from datetime import datetime

    decision_db = tmp_path / "decisions-with-engine-output.sqlite3"
    signal_db = tmp_path / "empty-signals.sqlite3"
    _write_decision_fixture(decision_db)
    directional = {
        "symbol": "BTCIRT",
        "timeframe": "1m",
        "timestamp": datetime.now(UTC).isoformat(),
        "direction": "LONG",
        "confidence": 0.72,
        "entry_price": 100.0,
        "stop_loss": 98.0,
        "take_profit": 104.0,
        "reasons": ["test"],
        "valid": True,
    }
    scenarios = {
        "long": {
            "side": "LONG",
            "entry": 100.0,
            "stop_loss": 98.0,
            "take_profit_1": 102.0,
            "take_profit_2": 104.0,
            "reward_risk": 2.0,
            "status": "SCENARIO_ONLY",
        },
        "short": {
            "side": "SHORT",
            "entry": 100.0,
            "stop_loss": 102.0,
            "take_profit_1": 98.0,
            "take_profit_2": 96.0,
            "reward_risk": 2.0,
            "status": "SCENARIO_ONLY",
        },
        "candidate": None,
        "setup_status": "NO_SETUP",
        "kind": "NON_AUTHORIZING_SCENARIO_PLANS",
    }
    directional_json = json.dumps(directional, sort_keys=True, separators=(",", ":"))
    scenarios_json = json.dumps(scenarios, sort_keys=True, separators=(",", ":"))
    recorded_at = datetime.now(UTC).isoformat()
    record = {
        "history_id": 1,
        "analysis_run_id": "run-fixture:1",
        "input_sha256": "a" * 64,
        "output_sha256": "b" * 64,
        "directional_json": directional_json,
        "scenarios_json": scenarios_json,
        "recorded_at": recorded_at,
    }
    payload = json.dumps(
        {"previous_hash": "", "record": record}, sort_keys=True, separators=(",", ":")
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    con = sqlite3.connect(decision_db)
    con.execute("""CREATE TABLE adjudicator_engine_outputs (
        history_id INTEGER PRIMARY KEY, analysis_run_id TEXT NOT NULL UNIQUE,
        input_sha256 TEXT NOT NULL, output_sha256 TEXT NOT NULL,
        directional_json TEXT NOT NULL, scenarios_json TEXT, recorded_at TEXT NOT NULL,
        previous_hash TEXT NOT NULL, record_hash TEXT NOT NULL
    )""")
    con.execute(
        "INSERT INTO adjudicator_engine_outputs VALUES (1,?,?,?,?,?,?,?,?)",
        (
            "run-fixture:1",
            "a" * 64,
            "b" * 64,
            directional_json,
            scenarios_json,
            recorded_at,
            "",
            digest,
        ),
    )
    con.commit()
    con.close()
    con = sqlite3.connect(signal_db)
    con.executescript(
        "CREATE TABLE signals (id INTEGER PRIMARY KEY, symbol TEXT, timeframe TEXT, side TEXT, signal_ts INTEGER, entry REAL, stop REAL, target REAL, score REAL, provider TEXT, status TEXT); CREATE TABLE signal_targets (id INTEGER PRIMARY KEY, signal_id INTEGER, target_key TEXT, target_price REAL);"
    )
    con.commit()
    con.close()
    monkeypatch.setattr(dashboard, "DECISION_DB", decision_db)
    monkeypatch.setattr(dashboard, "SIGNAL_DB", signal_db)

    result = dashboard._unified_decision_view()
    assert result["engine_outputs_persisted"] == 1
    assert result["latest"]["engine_output_status"] == "HASH_AND_RUN_LINK_VALID"
    assert result["directional_rows"][0]["direction"] == "LONG"
    assert result["directional_rows"][0]["stop"] == 98.0
    assert len(result["scenario_rows"]) == 2
    long_plan = next(row for row in result["scenario_rows"] if row["scenario_side"] == "LONG")
    assert (long_plan["tp1"], long_plan["tp2"]) == (102.0, 104.0)
    assert result["brackets_status"] == "ENGINE_SCENARIOS_PERSISTED"

def test_central_database_path_has_no_legacy_fallback(monkeypatch):
    monkeypatch.delenv("ATLAS_MARKET_DB_PATH", raising=False)
    assert dashboard._configured_path("ATLAS_MARKET_DB_PATH") is None

def test_external_journal_paths_require_explicit_configuration(monkeypatch):
    monkeypatch.delenv("APEX_DECISION_DB_PATH", raising=False)
    monkeypatch.delenv("CHARTANALYZER_JOURNAL_DB_PATH", raising=False)
    assert dashboard._configured_path("APEX_DECISION_DB_PATH") is None
    assert dashboard._configured_path("CHARTANALYZER_JOURNAL_DB_PATH") is None

def test_dashboard_storage_secret_must_be_strong(monkeypatch):
    monkeypatch.setenv("ATLAS_DASHBOARD_STORAGE_SECRET", "weak")
    try:
        dashboard._dashboard_storage_secret()
    except RuntimeError as exc:
        assert "at least 32 characters" in str(exc)
    else:
        raise AssertionError("weak dashboard storage secret was accepted")

def test_snapshot_is_unavailable_without_canonical_database_path(monkeypatch):
    monkeypatch.setattr(dashboard, "DB", None)
    result = dashboard._load_snapshot_uncached()
    assert result["status"] == "UNAVAILABLE"
    assert "no legacy database fallback" in result["error"]

def test_configured_external_paths_must_be_absolute(monkeypatch):
    monkeypatch.setenv("ATLAS_MARKET_DB_PATH", "runtime/old.sqlite3")
    try:
        dashboard._configured_path("ATLAS_MARKET_DB_PATH")
    except ValueError as exc:
        assert "absolute path" in str(exc)
    else:
        raise AssertionError("relative database path was accepted")
