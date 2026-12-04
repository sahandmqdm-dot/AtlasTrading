from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.agents.base import SignalSide
from atlas.analysis.engine import analyze_candles
from atlas.market_data.base import OHLCV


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
    assert len(scan.intelligence_links) == 15
    assert all(link.received for link in scan.intelligence_links)
    assert all(link.adjudicator_reviewed for link in scan.intelligence_links)
    assert len(scan.context["agent_intelligence_links"]) == 15
    assert scan.data_quality.allowed is True
    assert scan.source == "okx"
    assert scan.context["window_vwap_valid"] is True
    assert scan.context["window_vwap"] > 0
    assert scan.context["window_vwap_upper_1"] >= scan.context["window_vwap"]
    assert scan.context["window_vwap_lower_1"] <= scan.context["window_vwap"]
    assert scan.context["window_vwap_anchor_timestamp"] == rows[0].timestamp.isoformat()
    assert scan.consensus.side == SignalSide.LONG
    assert scan.consensus.veto is False
    assert scan.context["indicator_atr_baseline_pct"] != "N/A"
    assert scan.context["indicator_atr_recent_pct"] != "N/A"
    assert scan.context["indicator_atr_ratio"] != "N/A"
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


def test_historical_open_interest_and_symbol_specific_sentiment_reach_specialists():
    rows = _candles()
    scan = analyze_candles(
        rows,
        now=rows[-1].timestamp + timedelta(seconds=10),
        sentiment_scope="symbol_specific",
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



def test_vwap_diagnostics_report_position_slope_and_completed_candle_cross():
    rows = _candles(count=80)
    scan = analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=10))

    assert scan.context["window_vwap_valid"] is True
    assert scan.context["window_vwap_position"] in {"above", "below", "at"}
    assert scan.context["window_vwap_slope_direction"] in {"rising", "falling", "flat"}
    assert scan.context["window_vwap_cross"] in {"reclaim", "rejection", "none"}
    assert scan.context["window_vwap_volume_confirmed"] is False
    assert scan.context["window_vwap_neutral_band_pct"] == pytest.approx(0.02)


def test_vwap_diagnostics_do_not_emit_cross_when_prior_window_has_no_volume():
    rows = _candles(count=80)
    rows = [
        OHLCV(
            timestamp=row.timestamp,
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            volume=Decimal("0") if index < len(rows) - 1 else row.volume,
            symbol=row.symbol,
            timeframe=row.timeframe,
            source=row.source,
        )
        for index, row in enumerate(rows)
    ]
    scan = analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=10))

    assert scan.context["window_vwap_valid"] is True
    assert scan.context["window_vwap_cross"] == "unavailable"


def test_vwap_diagnostics_fail_closed_for_zero_volume_window():
    rows = _candles(count=80)
    rows = [
        OHLCV(
            timestamp=row.timestamp,
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            volume=Decimal("0"),
            symbol=row.symbol,
            timeframe=row.timeframe,
            source=row.source,
        )
        for row in rows
    ]
    scan = analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=10))

    assert scan.context["window_vwap_valid"] is False
    assert scan.context["window_vwap_position"] == "unavailable"
    assert scan.context["window_vwap_slope_direction"] == "unavailable"
    assert scan.context["window_vwap_cross"] == "unavailable"
    assert scan.context["window_vwap_volume_confirmed"] is False


@pytest.mark.parametrize(
    ("previous_close", "latest_close", "expected_cross"),
    [
        (Decimal("99"), Decimal("102"), "reclaim"),
        (Decimal("101"), Decimal("98"), "rejection"),
    ],
)
def test_vwap_cross_diagnostics_detect_only_confirmed_close_crosses(
    previous_close, latest_close, expected_cross
):
    rows = _candles(count=30)
    # Stable baseline makes both sides of the VWAP crossing deterministic.
    for index in range(len(rows) - 2):
        row = rows[index]
        rows[index] = OHLCV(
            timestamp=row.timestamp,
            open=Decimal("100"),
            high=Decimal("100.2"),
            low=Decimal("99.8"),
            close=Decimal("100"),
            volume=Decimal("100"),
            symbol=row.symbol,
            timeframe=row.timeframe,
            source=row.source,
        )
    for index in (-2, -1):
        row = rows[index]
        close = previous_close if index == -2 else latest_close
        rows[index] = OHLCV(
            timestamp=row.timestamp,
            open=close - Decimal("0.1"),
            high=close + Decimal("0.2"),
            low=close - Decimal("0.2"),
            close=close,
            volume=Decimal("300") if index == -1 else Decimal("100"),
            symbol=row.symbol,
            timeframe=row.timeframe,
            source=row.source,
        )

    scan = analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=10))

    assert scan.context["window_vwap_cross"] == expected_cross
    assert scan.context["window_vwap_volume_confirmed"] is True


def test_futures_risk_gate_requires_explicit_mark_and_tier_validation():
    rows = _candles()
    blocked = analyze_candles(
        rows,
        now=rows[-1].timestamp + timedelta(seconds=10),
        futures_risk_validated=False,
        futures_risk_reasons=("Mark Price unavailable",),
    )
    assert blocked.context["volatility_risk_ok"] is True
    assert blocked.context["futures_risk_validated"] is False
    assert blocked.context["risk_ok"] is False
    risk_agent = next(item for item in blocked.agent_results if item.agent == "risk_management")
    assert risk_agent.veto is True
    assert "risk approval absent or denied" in risk_agent.reasons[0]


def test_futures_risk_gate_can_pass_only_when_explicitly_validated():
    rows = _candles()
    passed = analyze_candles(
        rows,
        now=rows[-1].timestamp + timedelta(seconds=10),
        futures_risk_validated=True,
    )
    assert passed.context["volatility_risk_ok"] is True
    assert passed.context["futures_risk_validated"] is True
    assert passed.context["risk_ok"] is True
    risk_agent = next(item for item in passed.agent_results if item.agent == "risk_management")
    assert risk_agent.veto is False


def test_global_sentiment_is_contextual_and_never_votes_directionally():
    rows = _candles()
    scan = analyze_candles(
        rows,
        now=rows[-1].timestamp + timedelta(seconds=10),
        sentiment_scope="global_crypto_market",
        market_metrics={"sentiment_score": -0.9},
    )
    sentiment = next(x for x in scan.agent_results if x.agent == "sentiment")
    assert sentiment.side == SignalSide.HOLD
    assert sentiment.eligible is False
