from datetime import UTC, datetime
from types import SimpleNamespace

from atlas.trading.signal_store import SignalStore
from atlas.trading.signal_journal_bridge import evaluate_scan_targets, record_paper_candidate


def _objects():
    plan = SimpleNamespace(
        entry=100.0, stop_loss=95.0, take_profit_1=105.0,
        take_profit_2=110.0,
    )
    scan = SimpleNamespace(
        symbol="BTCUSDT", timeframe="15m", source="okx",
        latest_timestamp=datetime(2026, 12, 14, 12, 0, tzinfo=UTC),
        data_quality=SimpleNamespace(allowed=True),
        final_decision=SimpleNamespace(
            status="DECIDED", side="LONG",
            reasoning=("two independent families and context agree",),
        ),
        consensus=SimpleNamespace(
            side=SimpleNamespace(value="LONG"), eligible=True, veto=False,
        ),
        scenarios=SimpleNamespace(
            setup_status="READY", candidate=SimpleNamespace(value="LONG"),
            long=plan, short=None,
        ),
    )
    chief = SimpleNamespace(
        status="PAPER_CANDIDATE", recommendation="BUY", direction="LONG",
        execution_authorization="NONE", entry=100.0, stop_loss=95.0,
        take_profit=110.0, evidence_strength_score=0.72,
        supporting_evidence=("trend family confirms",),
    )
    risk = SimpleNamespace(
        allowed=True, status="NORMAL", symbol="BTCUSDT",
        direction=SimpleNamespace(value="LONG"),
    )
    return scan, chief, risk


def test_only_fully_gated_chief_candidate_is_recorded_with_two_targets(tmp_path):
    scan, chief, risk = _objects()
    store = SignalStore(tmp_path / "signals.sqlite3")

    signal_id = record_paper_candidate(scan, chief, risk, store=store)
    assert signal_id is not None
    rows = store.target_history(signal_id)
    assert [(row["target_key"], row["target_price"]) for row in rows] == [
        ("TP1", 105.0), ("TP2", 110.0),
    ]
    signal = store.history(1)[0]
    assert signal["temporal_status"] == "UNCONFIGURED"
    assert signal["expected_time_min_seconds"] is None
    assert signal["prediction_expiry_seconds"] is None


def test_candidate_recording_is_idempotent_across_dashboard_rerenders(tmp_path):
    scan, chief, risk = _objects()
    store = SignalStore(tmp_path / "signals.sqlite3")
    first = record_paper_candidate(scan, chief, risk, store=store)
    second = record_paper_candidate(scan, chief, risk, store=store)
    assert first == second
    assert len(store.history(10)) == 1


def test_all_final_gates_fail_closed(tmp_path):
    scan, chief, risk = _objects()
    store = SignalStore(tmp_path / "signals.sqlite3")

    chief.status = "BLOCKED"
    assert record_paper_candidate(scan, chief, risk, store=store) is None
    chief.status = "PAPER_CANDIDATE"

    scan.data_quality.allowed = False
    assert record_paper_candidate(scan, chief, risk, store=store) is None
    scan.data_quality.allowed = True

    risk.status = "CRITICAL"
    assert record_paper_candidate(scan, chief, risk, store=store) is None
    risk.status = "NORMAL"

    assert store.history(10) == []


def test_conflicting_or_incomplete_target_bracket_is_not_recorded(tmp_path):
    scan, chief, risk = _objects()
    scan.scenarios.long.take_profit_1 = 111.0
    store = SignalStore(tmp_path / "signals.sqlite3")
    assert record_paper_candidate(scan, chief, risk, store=store) is None
    assert store.history(10) == []


def test_target_evaluation_requires_complete_contiguous_post_signal_path(tmp_path):
    scan, chief, risk = _objects()
    store = SignalStore(tmp_path / "signals.sqlite3")
    signal_id = record_paper_candidate(scan, chief, risk, store=store)
    from datetime import timedelta
    from decimal import Decimal
    from atlas.market_data.base import OHLCV

    start = scan.latest_timestamp + timedelta(minutes=15)
    candles = [
        OHLCV(start - timedelta(hours=1), Decimal("98"), Decimal("100"), Decimal("97"), Decimal("99"), Decimal("10"), "BTCUSDT", "15m", "okx"),
        OHLCV(start, Decimal("100"), Decimal("106"), Decimal("99"), Decimal("104"), Decimal("10"), "BTCUSDT", "15m", "okx"),
        OHLCV(start + timedelta(minutes=15), Decimal("104"), Decimal("111"), Decimal("103"), Decimal("109"), Decimal("10"), "BTCUSDT", "15m", "okx"),
    ]
    scan.latest_timestamp = start + timedelta(minutes=15)
    assert evaluate_scan_targets(scan, candles, store=store) == 1
    targets = {row["target_key"]: row for row in store.target_history(signal_id)}
    assert targets["TP1"]["temporal_status"] == "HIT_UNSCORED"
    assert targets["TP2"]["temporal_status"] == "HIT_UNSCORED"
    assert targets["TP1"]["hit_ts_ms"] == int(start.timestamp() * 1000)
    assert targets["TP2"]["hit_ts_ms"] == int((start + timedelta(minutes=15)).timestamp() * 1000)


def test_target_evaluation_refuses_missing_first_candle(tmp_path):
    scan, chief, risk = _objects()
    store = SignalStore(tmp_path / "signals.sqlite3")
    signal_id = record_paper_candidate(scan, chief, risk, store=store)
    from datetime import timedelta
    from decimal import Decimal
    from atlas.market_data.base import OHLCV

    start = scan.latest_timestamp + timedelta(minutes=30)  # 15m gap at signal boundary
    candles = [
        OHLCV(start, Decimal("100"), Decimal("106"), Decimal("99"), Decimal("104"), Decimal("10"), "BTCUSDT", "15m", "okx"),
    ]
    scan.latest_timestamp = start
    assert evaluate_scan_targets(scan, candles, store=store) == 0
    assert all(row["temporal_status"] == "UNCONFIGURED" for row in store.target_history(signal_id))


def test_opposite_direction_for_same_candle_is_not_a_second_prediction(tmp_path):
    scan, chief, risk = _objects()
    store = SignalStore(tmp_path / "signals.sqlite3")
    first = record_paper_candidate(scan, chief, risk, store=store)
    chief.direction = "SHORT"
    chief.recommendation = "SELL"
    scan.final_decision.side = "SHORT"
    scan.consensus.side.value = "SHORT"
    scan.scenarios.candidate.value = "SHORT"
    scan.scenarios.short = SimpleNamespace(
        entry=100.0, stop_loss=105.0, take_profit_1=95.0, take_profit_2=90.0,
    )
    chief.stop_loss = 105.0
    chief.take_profit = 90.0
    assert record_paper_candidate(scan, chief, risk, store=store) is None
    assert len(store.history(10)) == 1
    assert store.history(10)[0]["id"] == first
