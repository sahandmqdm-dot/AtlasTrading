from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.agents.base import SignalSide
from atlas.analysis.engine import analyze_candles
from atlas.market_data.base import OHLCV


@pytest.fixture(autouse=True)
def isolate_decision_journal(tmp_path, monkeypatch):
    """Never let fixture-based engine tests append to the operator journal."""
    import atlas.analysis.engine as engine

    original_save_snapshot = engine.save_snapshot

    def save_to_test_journal(**kwargs):
        return original_save_snapshot(
            **kwargs,
            database=tmp_path / "decision_history.sqlite3",
        )

    # Engine-output persistence is tested independently against a temp journal.
    # Keep unit tests isolated even when they stub save_snapshot with synthetic IDs.
    monkeypatch.setattr(engine, "save_snapshot", save_to_test_journal)
    monkeypatch.setattr(engine, "save_engine_outputs", lambda **_kwargs: None)


def _candles(*, source: str = "okx", count: int = 80) -> list[OHLCV]:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = []
    for index in range(count):
        close = Decimal("100") + Decimal(index) / Decimal("10")
        rows.append(
            OHLCV(
                timestamp=start + timedelta(minutes=15 * index),
                open=close - Decimal("0.05"),
                high=close + Decimal("0.2"),
                low=close - Decimal("0.2"),
                close=close,
                volume=Decimal("100") + Decimal(index),
                symbol="BTC-USDT-SWAP",
                timeframe="15m",
                source=source,
            )
        )
    return rows


def test_engine_runs_all_fifteen_agents_without_wallet_balance_veto():
    rows = _candles()
    scan = analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=10))

    assert len(scan.agent_results) == 15
    assert scan.data_quality.allowed is True
    assert scan.source == "okx"
    assert scan.consensus.side == SignalSide.LONG
    assert scan.consensus.veto is False
    assert scan.directional_signal.direction.value == "LONG"
    portfolio = next(item for item in scan.agent_results if item.agent == "portfolio_manager")
    assert portfolio.veto is False
    assert "wallet balances are isolated" in portfolio.reasons[0]


def test_wallet_balance_fields_are_rejected_from_market_metrics():
    rows = _candles()
    with pytest.raises(ValueError, match="Unsupported market metric: wallet_balance"):
        analyze_candles(
            rows,
            now=rows[-1].timestamp + timedelta(seconds=10),
            market_metrics={"wallet_balance": 1_000_000},
        )


def test_data_age_is_measured_from_confirmed_candle_close():
    rows = _candles()
    scan = analyze_candles(
        rows,
        now=rows[-1].timestamp + timedelta(minutes=27),
        max_age_seconds=16 * 60,
    )
    assert scan.data_age_seconds == pytest.approx(12 * 60)
    assert scan.data_quality.allowed is True


def test_confirmed_candle_stale_after_close_grace_period():
    rows = _candles()
    scan = analyze_candles(
        rows,
        now=rows[-1].timestamp + timedelta(minutes=32),
        max_age_seconds=16 * 60,
    )
    assert scan.data_age_seconds == pytest.approx(17 * 60)
    assert scan.data_quality.allowed is False


def test_stale_candles_do_not_pass_quality_gate():
    rows = _candles()
    scan = analyze_candles(rows, now=rows[-1].timestamp + timedelta(hours=2))

    assert scan.data_quality.allowed is False
    assert scan.data_quality.decision.value == "HOLD"
    assert scan.consensus.veto is True
    assert len(scan.agent_results) == 15
    assert scan.final_decision is not None
    assert scan.final_decision.side == "HOLD"
    assert scan.final_decision.status == "VETO"
    assert any("data_quality" in item for item in scan.final_decision.evidence_against)


def test_too_few_candles_rejected():
    with pytest.raises(ValueError, match="At least 30"):
        analyze_candles(_candles(count=20))


def test_mixed_provider_sources_rejected_by_quality_gate():
    rows = _candles()
    last = rows[-1]
    rows[-1] = OHLCV(
        timestamp=last.timestamp,
        open=last.open,
        high=last.high,
        low=last.low,
        close=last.close,
        volume=last.volume,
        symbol=last.symbol,
        timeframe=last.timeframe,
        source="bybit",
    )
    scan = analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=1))

    assert scan.data_quality.allowed is False
    assert scan.consensus.veto is True


def test_live_derivatives_metrics_reach_their_specialist_agents():
    rows = _candles()
    scan = analyze_candles(
        rows,
        now=rows[-1].timestamp + timedelta(seconds=10),
        market_metrics={
            "funding_rate": 0.001,
            "open_interest": 1234.5,
            "order_flow_imbalance": 0.4,
            "liquidation_imbalance": 0.5,
            "liquidation_count": 20,
        },
    )
    by_name = {result.agent: result for result in scan.agent_results}

    assert by_name["funding_rate"].side == SignalSide.SHORT
    assert by_name["order_flow"].side == SignalSide.LONG
    assert by_name["liquidation_analysis"].side == SignalSide.LONG
    assert "historical change unavailable" in by_name["open_interest"].reasons[0]


def test_historical_open_interest_and_global_sentiment_reach_specialists():
    rows = _candles()
    scan = analyze_candles(
        rows,
        now=rows[-1].timestamp + timedelta(seconds=10),
        market_metrics={
            "open_interest": 1234.5,
            "open_interest_change_pct": 2.4,
            "sentiment_score": 0.8,
            "exchange_maintenance_margin_rate": 0.004,
            "exchange_initial_margin_rate": 0.01,
            "exchange_risk_tier": 1,
        },
    )
    by_name = {result.agent: result for result in scan.agent_results}
    assert by_name["open_interest"].side == SignalSide.LONG
    assert by_name["sentiment"].side == SignalSide.LONG
    assert scan.context["open_interest_change_pct"] == pytest.approx(2.4)
    assert scan.context["exchange_maintenance_margin_rate"] == pytest.approx(0.004)


def test_invalid_derivatives_metric_is_rejected():
    rows = _candles()
    with pytest.raises(ValueError, match="outside valid range"):
        analyze_candles(
            rows,
            now=rows[-1].timestamp + timedelta(seconds=10),
            market_metrics={"order_flow_imbalance": 2.0},
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("open", Decimal("NaN"), "non-finite"),
        ("high", Decimal("Infinity"), "non-finite"),
        ("low", Decimal("0"), "inconsistent"),
        ("volume", Decimal("-1"), "inconsistent"),
        ("high", Decimal("1"), "inconsistent"),
    ],
)
def test_engine_rejects_nonfinite_or_inconsistent_ohlcv(field, value, message):
    rows = _candles()
    last = rows[-1]
    values = {
        "timestamp": last.timestamp,
        "open": last.open,
        "high": last.high,
        "low": last.low,
        "close": last.close,
        "volume": last.volume,
        "symbol": last.symbol,
        "timeframe": last.timeframe,
        "source": last.source,
    }
    values[field] = value
    rows[-1] = OHLCV(**values)
    with pytest.raises(ValueError, match=message):
        analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=1))


def test_future_dated_candles_are_rejected():
    rows = _candles()
    with pytest.raises(ValueError, match="future timestamp"):
        analyze_candles(rows, now=rows[-1].timestamp - timedelta(seconds=10))


def test_large_missing_candle_gap_fails_data_quality_closed():
    rows = _candles()
    gap_index = 40
    for index in range(gap_index, len(rows)):
        candle = rows[index]
        rows[index] = OHLCV(
            timestamp=candle.timestamp + timedelta(hours=2),
            open=candle.open,
            high=candle.high,
            low=candle.low,
            close=candle.close,
            volume=candle.volume,
            symbol=candle.symbol,
            timeframe=candle.timeframe,
            source=candle.source,
        )
    scan = analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=1))

    assert scan.data_quality.allowed is False
    assert scan.consensus.veto is True
    assert scan.directional_signal.valid is False


def test_unsupported_provider_cannot_receive_final_direction():
    rows = _candles(source="bybit")
    scan = analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=1))

    assert scan.data_quality.allowed is False
    assert scan.final_decision is not None
    assert scan.final_decision.side == "HOLD"
    assert scan.final_decision.status == "VETO"
    assert any("data_quality" in item for item in scan.final_decision.evidence_against)


def test_engine_emits_complete_audit_envelope_and_journals_its_identity(monkeypatch):
    import atlas.analysis.engine as engine

    captured = {}
    monkeypatch.setattr(
        engine,
        "save_snapshot",
        lambda **kwargs: captured.update(kwargs) or 77,
    )
    rows = _candles()
    scan = analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=10))

    assert scan.audit is not None
    assert scan.audit.specialist_count == 15
    assert len(set(scan.audit.specialist_roster)) == 15
    assert set(dict(scan.audit.execution_ms)) == set(scan.audit.specialist_roster)
    assert all(ms >= 0 for ms in dict(scan.audit.execution_ms).values())
    assert len(scan.audit.input_sha256) == 64
    assert len(scan.audit.output_sha256) == 64
    assert scan.audit.execution_mode == "READ_ONLY_RESEARCH"
    assert scan.decision_history_id == 77
    assert captured["context"]["audit_run_id"] == scan.audit.run_id
    assert captured["context"]["audit_input_sha256"] == scan.audit.input_sha256
    assert captured["context"]["audit_output_sha256"] == scan.audit.output_sha256


def test_specialist_runtime_failure_is_a_hard_veto_and_is_audited(monkeypatch):
    import atlas.analysis.engine as engine

    agents = list(engine.build_default_agents())
    broken = agents[2]

    def fail(_context):
        raise RuntimeError("simulated specialist crash")

    monkeypatch.setattr(broken, "analyze", fail)
    monkeypatch.setattr(engine, "build_default_agents", lambda: tuple(agents))
    monkeypatch.setattr(engine, "save_snapshot", lambda **_kwargs: 88)

    rows = _candles()
    scan = analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=10))

    assert scan.audit is not None
    assert scan.audit.failed_specialists == (broken.name,)
    failed_report = next(r for r in scan.agent_results if r.agent == broken.name)
    assert failed_report.veto is True
    assert scan.consensus.side == SignalSide.HOLD
    assert scan.consensus.veto is True
    assert scan.final_decision is not None
    assert scan.final_decision.status == "VETO"


def test_engine_independence_audit_is_a_hard_gate(monkeypatch):
    from types import SimpleNamespace

    import atlas.analysis.engine as engine

    monkeypatch.setattr(
        engine,
        "audit_consensus",
        lambda _reports: SimpleNamespace(
            status="REJECTED_DUPLICATE_AGENT_REPORTS",
            independence_score=0.0,
        ),
    )
    monkeypatch.setattr(engine, "save_snapshot", lambda **_kwargs: 99)

    rows = _candles()
    scan = analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=10))

    assert scan.independence_audit is not None
    assert scan.independence_audit.status == "REJECTED_DUPLICATE_AGENT_REPORTS"
    assert scan.final_decision is not None
    assert scan.final_decision.status == "VETO"
    assert any("consensus_independence" in item for item in scan.final_decision.evidence_against)
    assert scan.consensus.veto is True


def test_engine_surfaces_specialist_execution_failure_reason(monkeypatch):
    import atlas.analysis.engine as engine

    agents = engine.build_default_agents()

    class BrokenSpecialist:
        name = agents[0].name

        def analyze(self, context):
            raise RuntimeError("controlled test failure")

    monkeypatch.setattr(engine, "build_default_agents", lambda: (BrokenSpecialist(), *agents[1:]))
    rows = _candles()
    scan = engine.analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=10))

    failed = scan.agent_results[0]
    assert failed.agent == "market_regime"
    assert failed.veto is True
    assert "RuntimeError" in failed.reasons[0]
    assert "controlled test failure" in failed.reasons[0]
    assert scan.audit is not None
    assert scan.audit.failed_specialists == ("market_regime",)


def _bybit_candles() -> list[OHLCV]:
    rows = _candles(source="bybit")
    return [
        OHLCV(
            timestamp=row.timestamp,
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            volume=row.volume,
            symbol="BTCUSDT",
            timeframe=row.timeframe,
            source=row.source,
        )
        for row in rows
    ]


def _valid_order_book_gate() -> dict[str, object]:
    return {
        "state": "PASS",
        "pit_eligible": True,
        "source": "bybit",
        "instrument": "BTCUSDT",
        "sequence_state": "SYNCHRONIZED",
        "last_sequence": 101,
        "last_event_kind": "BYBIT_DELTA",
        "event_age_seconds": 0.1,
        "journal_hash_valid": True,
        "clock_authority_allowed": True,
        "reasons": [],
    }


def test_required_order_book_gate_blocks_consensus_and_scenarios_when_missing():
    rows = _bybit_candles()
    scan = analyze_candles(
        rows,
        now=rows[-1].timestamp + timedelta(seconds=10),
        verified_futures_provider="bybit:linear",
        required_evidence=("order_book",),
    )
    assert scan.data_quality.allowed is True
    assert len(scan.agent_results) == 15
    assert scan.consensus.veto is True
    assert scan.final_decision is not None
    assert scan.final_decision.status == "VETO"
    assert any("order_book_quality" in item for item in scan.final_decision.evidence_against)
    assert scan.context["order_book_gate_state"] == "BLOCKED"
    assert scan.context["risk_ok"] is False
    assert scan.scenarios is None
    assert scan.directional_signal.direction is None


def test_required_order_book_gate_passes_for_matching_fresh_hashed_stream():
    rows = _bybit_candles()
    scan = analyze_candles(
        rows,
        now=rows[-1].timestamp + timedelta(seconds=10),
        verified_futures_provider="bybit:linear",
        required_evidence=("order_book",),
        order_book_gate=_valid_order_book_gate(),
    )
    assert scan.context["order_book_gate_state"] == "PASS"
    assert scan.context["order_book_required"] is True
    assert scan.context["order_book_sequence"] == 101
    assert scan.context["risk_ok"] is True
    assert scan.consensus.veto is False
    assert scan.scenarios is not None


def test_order_book_gate_is_not_a_global_requirement_for_other_strategies():
    rows = _bybit_candles()
    scan = analyze_candles(
        rows,
        now=rows[-1].timestamp + timedelta(seconds=10),
        verified_futures_provider="bybit:linear",
        order_book_gate={"state": "BLOCKED", "pit_eligible": False},
    )
    assert scan.context["order_book_gate_state"] == "NOT_REQUIRED"
    assert scan.context["order_book_required"] is False
    assert scan.consensus.veto is False
    assert scan.scenarios is not None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("instrument", "ETHUSDT"),
        ("sequence_state", "RESNAPSHOT_REQUIRED"),
        ("journal_hash_valid", False),
        ("clock_authority_allowed", False),
        ("event_age_seconds", 2.5),
        ("last_event_kind", "STREAM_RESET"),
    ],
)
def test_required_order_book_gate_rejects_mismatched_or_invalid_evidence(field, value):
    rows = _bybit_candles()
    gate = _valid_order_book_gate()
    gate[field] = value
    scan = analyze_candles(
        rows,
        now=rows[-1].timestamp + timedelta(seconds=10),
        verified_futures_provider="bybit:linear",
        required_evidence=("order_book",),
        order_book_gate=gate,
    )
    assert scan.consensus.veto is True
    assert scan.context["order_book_gate_state"] == "BLOCKED"
    assert scan.final_decision is not None
    assert scan.final_decision.status == "VETO"


def test_required_evidence_rejects_unknown_or_duplicate_names():
    rows = _bybit_candles()
    with pytest.raises(ValueError, match="Unsupported required evidence"):
        analyze_candles(rows, required_evidence=("open_interest",))
    with pytest.raises(ValueError, match="duplicate"):
        analyze_candles(rows, required_evidence=("order_book", "order_book"))


def test_order_book_pit_gate_evaluator_output_is_consumed_by_analysis_engine(tmp_path):
    from atlas.market_data.order_book_gate import evaluate_order_book_pit_gate
    from atlas.market_data.order_book_journal import OrderBookJournal

    rows = _bybit_candles()
    reference_time = rows[-1].timestamp + timedelta(seconds=10)
    journal = OrderBookJournal(tmp_path / "engine-book.sqlite3")
    journal.invalidate_stream(
        source="bybit",
        instrument="BTCUSDT",
        received_at=reference_time - timedelta(milliseconds=100),
        reason="test connection boundary",
    )
    journal.record_snapshot(
        source="bybit",
        instrument="BTCUSDT",
        bids=[["99", "2"]],
        asks=[["101", "3"]],
        observed_at=reference_time - timedelta(milliseconds=100),
        received_at=reference_time - timedelta(milliseconds=50),
        processed_at=reference_time - timedelta(milliseconds=25),
        timestamp_precision="ms",
        source_clock="BYBIT_ORDERBOOK_CTS",
        sequence=100,
        raw_payload={
            "type": "snapshot",
            "data": {"s": "BTCUSDT", "u": 100},
            "cts": int((reference_time - timedelta(milliseconds=100)).timestamp() * 1000),
        },
        as_of=reference_time,
        max_age_seconds=5,
    )
    journal.record_bybit_delta(
        source="bybit",
        instrument="BTCUSDT",
        update_id=101,
        observed_at=reference_time - timedelta(milliseconds=20),
        received_at=reference_time - timedelta(milliseconds=10),
        processed_at=reference_time,
        timestamp_precision="ms",
        raw_payload={
            "type": "delta",
            "data": {"s": "BTCUSDT", "u": 101},
            "cts": int((reference_time - timedelta(milliseconds=20)).timestamp() * 1000),
        },
        reconstruction_accepted=True,
        reconstruction_reason="delta applied",
    )
    gate = evaluate_order_book_pit_gate(
        tmp_path / "engine-book.sqlite3",
        source="bybit",
        instrument="BTCUSDT",
        clock_authority_gate={
            "status": "PASS_FOR_LOCAL_TIMESTAMPING",
            "timestamp_ingestion_allowed": True,
        },
        now=reference_time,
    )
    assert gate.pit_eligible is True

    scan = analyze_candles(
        rows,
        now=reference_time,
        verified_futures_provider="bybit:linear",
        required_evidence=("order_book",),
        order_book_gate=gate.to_dict(),
    )
    assert scan.context["order_book_gate_state"] == "PASS"
    assert scan.context["order_book_sequence"] == 101
    assert scan.consensus.veto is False
    assert scan.final_decision is not None
    assert scan.final_decision.status != "VETO"
