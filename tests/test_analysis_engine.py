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
    assert scan.data_quality.allowed is True
    assert scan.source == "okx"
    assert scan.context["regime_label"] == "range_or_transition"
    assert scan.consensus.side == SignalSide.HOLD
    assert scan.consensus.veto is True
    assert scan.evidence.accepted is False
    assert any("evidence_quality" in reason for reason in scan.consensus.reasons)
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


def test_stale_candles_do_not_pass_quality_gate():
    rows = _candles()
    scan = analyze_candles(rows, now=rows[-1].timestamp + timedelta(hours=2))

    assert scan.data_quality.allowed is False
    assert scan.data_quality.decision.value == "HOLD"
    assert scan.consensus.veto is True
    assert len(scan.agent_results) == 15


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
    assert scan.evidence.accepted is False


def test_invalid_derivatives_metric_is_rejected():
    rows = _candles()
    with pytest.raises(ValueError, match="outside valid range"):
        analyze_candles(
            rows,
            now=rows[-1].timestamp + timedelta(seconds=10),
            market_metrics={"order_flow_imbalance": 2.0},
        )


def test_engine_rejects_unsorted_input_instead_of_silently_sorting():
    rows = _candles()
    rows[1], rows[2] = rows[2], rows[1]
    with pytest.raises(ValueError, match="timestamps are not strictly increasing"):
        analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=10))


def test_engine_exposes_non_blocking_candle_gap_warnings():
    rows = _candles()
    shift = timedelta(minutes=15)
    for index in range(41, len(rows)):
        row = rows[index]
        rows[index] = OHLCV(
            timestamp=row.timestamp + shift,
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            volume=row.volume,
            symbol=row.symbol,
            timeframe=row.timeframe,
            source=row.source,
        )
    scan = analyze_candles(rows, now=rows[-1].timestamp + timedelta(seconds=10))
    assert scan.data_quality.allowed
    assert any("gap detected" in warning for warning in scan.integrity_warnings)
