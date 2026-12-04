from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from atlas.trading.futures_risk import (
    FuturesRiskInput,
    FuturesRiskReport,
    assess_futures_position_risk,
)
from atlas.trading.kill_switch import PersistentKillSwitch
from atlas.trading.models import Direction, RiskParameters
from atlas.trading.risk import calculate_position_risk, estimate_liquidation_price


@pytest.fixture
def valid_risk_input():
    now = datetime.now(UTC)
    return FuturesRiskInput(
        symbol="BTCUSDT",
        direction=Direction.LONG,
        entry_price=100.0,
        mark_price=100.0,
        quantity=2.0,
        leverage=5.0,
        maintenance_margin_rate=0.005,
        tier_source="okx_public_position_tiers",
        tier_fetched_at=now - timedelta(seconds=10),
        tier_symbol="BTCUSDT",
        max_leverage=50.0,
        now=now,
        mark_price_source="okx_mark_price",
        mark_fetched_at=now - timedelta(seconds=5),
        max_mark_age_seconds=30,
    )


def test_exchange_tiers_with_mmr_above_ten_percent_are_valid():
    tiers = [
        {
            "tier": 1,
            "min_size": 0.0,
            "max_size": 1000.0,
            "maintenance_margin_rate": 0.004,
            "initial_margin_rate": 0.006,
            "max_leverage": 100.0,
            "source": "okx_public_position_tiers",
        },
        {
            "tier": 22,
            "min_size": 380000.01,
            "max_size": 400000.0,
            "maintenance_margin_rate": 0.1025,
            "initial_margin_rate": 0.115,
            "max_leverage": 8.69,
            "source": "okx_public_position_tiers",
        },
        {
            "tier": 99,
            "min_size": 1920000.01,
            "max_size": 1940000.0,
            "maintenance_margin_rate": 0.4875,
            "initial_margin_rate": 0.5,
            "max_leverage": 2.0,
            "source": "okx_public_position_tiers",
        },
    ]
    risk = calculate_position_risk(
        Direction.LONG,
        100.0,
        95.0,
        RiskParameters(fixed_quote_notional=100.0),
        exchange_tiers=tiers,
        contract_value=0.01,
    )
    assert risk.risk_tier == 1
    assert risk.maintenance_margin_rate == pytest.approx(0.004)
    # A high exchange MMR is mathematically supported; the exchange max leverage
    # must still constrain the position separately.
    liquidation = estimate_liquidation_price(
        Direction.LONG, 100.0, leverage=2.0, maintenance_margin_rate=0.4875
    )
    assert liquidation == pytest.approx(97.5609756097561)
    with pytest.raises(ValueError, match="Maintenance margin rate"):
        estimate_liquidation_price(Direction.LONG, 100.0, leverage=2.0, maintenance_margin_rate=1.0)


def test_mark_price_drives_liquidation_distance(valid_risk_input):
    report = assess_futures_position_risk(
        replace(
            valid_risk_input,
            mark_price=101.0,
            exchange_liquidation_price=82.0,
            liquidation_price_source="exchange_position_snapshot",
        )
    )
    assert report.allowed
    assert report.status == "NORMAL"
    assert report.mark_price == 101.0
    assert report.liquidation_price == 82.0
    assert report.liquidation_distance_pct == pytest.approx((101 - 82) / 101 * 100)
    assert report.notional == 202.0


@pytest.mark.parametrize(
    ("mark", "expected_status", "allowed"),
    [
        (100.5, "LIQUIDATION_NEAR", False),
        (101.5, "CRITICAL", False),
        (103.0, "WARNING", True),
        (110.0, "NORMAL", True),
    ],
)
def test_long_liquidation_distance_bands(valid_risk_input, mark, expected_status, allowed):
    # Supplied exchange liquidation is 100; distance is measured from mark.
    data = replace(
        valid_risk_input,
        mark_price=mark,
        exchange_liquidation_price=100.0,
        liquidation_price_source="exchange",
    )
    report = assess_futures_position_risk(data)
    assert report.status == expected_status
    assert report.allowed is allowed


def test_short_uses_opposite_liquidation_side(valid_risk_input):
    data = replace(
        valid_risk_input,
        direction=Direction.SHORT,
        mark_price=100.0,
        exchange_liquidation_price=106.0,
        liquidation_price_source="exchange",
    )
    report = assess_futures_position_risk(data)
    assert report.status == "NORMAL"
    assert report.liquidation_distance_pct == pytest.approx(6.0)


@pytest.mark.parametrize(
    "changes",
    [
        {"tier_symbol": "ETHUSDT"},
        {"tier_fetched_at": datetime(2020, 1, 1, tzinfo=UTC)},
        {"margin_mode": "cross"},
        {"contract_type": "inverse"},
        {"leverage": 60.0},
        {"tier_source": ""},
        {"exchange_liquidation_price": 101.0, "liquidation_price_source": "exchange"},
    ],
)
def test_unsupported_or_untrusted_risk_inputs_fail_closed(valid_risk_input, changes):
    report = assess_futures_position_risk(replace(valid_risk_input, **changes))
    assert not report.allowed
    assert report.status == "UNKNOWN"
    assert report.reasons


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 0.0, -1.0, True])
def test_invalid_mark_price_fails_closed(valid_risk_input, bad):
    report = assess_futures_position_risk(replace(valid_risk_input, mark_price=bad))
    assert not report.allowed
    assert report.status == "UNKNOWN"


def test_exchange_liquidation_price_must_be_on_correct_side(valid_risk_input):
    report = assess_futures_position_risk(
        replace(
            valid_risk_input, exchange_liquidation_price=101.0, liquidation_price_source="exchange"
        )
    )
    assert not report.allowed
    assert report.status == "UNKNOWN"


def test_paper_futures_entry_requires_matching_allowed_risk_report(tmp_path):
    from atlas.execution.paper import PaperTradingEngine
    from atlas.trading.ledger import PaperLedger
    from atlas.trading.models import TradeSignal

    now = datetime.now(UTC)
    ledger = PaperLedger(tmp_path / "futures-gate.sqlite")
    engine = PaperTradingEngine(
        ledger, PersistentKillSwitch(tmp_path / "isolated-kill-switch.json")
    )
    signal = TradeSignal("BTCUSDT", "15m", now, Direction.LONG, 0.8, 100.0, 95.0, 110.0)
    missing = engine.process_futures(
        signal, current_price=100.0, mark_price=100.0, risk_report=None
    )
    assert missing.action.value == "BLOCKED"
    assert ledger.get_open_position("BTCUSDT") is None

    risk = assess_futures_position_risk(
        FuturesRiskInput(
            symbol="BTCUSDT",
            direction=Direction.LONG,
            entry_price=100.0,
            mark_price=100.0,
            quantity=1.0,
            leverage=2.0,
            maintenance_margin_rate=0.005,
            tier_source="okx_public_position_tiers",
            tier_fetched_at=now,
            tier_symbol="BTCUSDT",
            max_leverage=50.0,
            exchange_liquidation_price=50.0,
            liquidation_price_source="exchange",
            now=now,
            mark_price_source="okx_mark_price",
            mark_fetched_at=now,
            max_mark_age_seconds=30,
        )
    )
    opened = engine.process_futures(signal, current_price=100.0, mark_price=100.0, risk_report=risk)
    assert opened.action.value == "OPEN_LONG"
    assert ledger.get_open_position("BTCUSDT") is not None
    ledger.close()


def test_paper_futures_entry_blocks_mark_mismatch_and_wrong_symbol(tmp_path):
    from atlas.execution.paper import PaperTradingEngine
    from atlas.trading.ledger import PaperLedger
    from atlas.trading.models import TradeSignal

    now = datetime.now(UTC)
    ledger = PaperLedger(tmp_path / "futures-gate-mismatch.sqlite")
    engine = PaperTradingEngine(
        ledger, PersistentKillSwitch(tmp_path / "isolated-kill-switch.json")
    )
    signal = TradeSignal("BTCUSDT", "15m", now, Direction.LONG, 0.8, 100.0, 95.0, 110.0)
    risk = FuturesRiskReport(
        True,
        "NORMAL",
        "BTCUSDT",
        100.0,
        50.0,
        50.0,
        100.0,
        0.005,
        "exchange",
        ("ok",),
    )
    mismatch = engine.process_futures(
        signal, current_price=100.0, mark_price=99.0, risk_report=risk
    )
    assert mismatch.action.value == "BLOCKED"
    wrong_symbol = replace(risk, symbol="ETHUSDT")
    rejected = engine.process_futures(
        signal, current_price=100.0, mark_price=100.0, risk_report=wrong_symbol
    )
    assert rejected.action.value == "BLOCKED"
    assert ledger.get_open_position("BTCUSDT") is None
    ledger.close()


def test_risk_primitives_reject_invalid_direction_and_boolean_numeric_values():
    from atlas.trading.models import RiskParameters
    from atlas.trading.risk import (
        build_bracket,
        estimate_liquidation_price,
        quantity_for_fixed_notional,
    )

    parameters = RiskParameters()
    with pytest.raises(ValueError, match="Direction"):
        build_bracket("LONG", 100.0, 1.0, parameters)
    with pytest.raises(ValueError, match="Direction"):
        estimate_liquidation_price("LONG", 100.0, leverage=2, maintenance_margin_rate=0.005)
    with pytest.raises(ValueError, match="Price"):
        quantity_for_fixed_notional(True, parameters)
    with pytest.raises(ValueError, match="Leverage"):
        estimate_liquidation_price(
            Direction.LONG, 100.0, leverage=True, maintenance_margin_rate=0.005
        )


def test_short_bracket_rejects_nonpositive_take_profit():
    from atlas.trading.models import RiskParameters
    from atlas.trading.risk import build_bracket

    with pytest.raises(ValueError, match="take-profit"):
        build_bracket(
            Direction.SHORT,
            100.0,
            40.0,
            RiskParameters(atr_multiple_stop=1.8, reward_risk_ratio=2.0),
        )


def test_risk_gate_rejects_boolean_atr_percentage():
    from atlas.trading.models import RiskParameters
    from atlas.trading.risk import risk_gate

    allowed, reason = risk_gate(atr_pct=True, data_valid=True, parameters=RiskParameters())
    assert allowed is False
    assert "invalid" in reason


def test_mark_price_source_and_freshness_are_required(valid_risk_input):
    missing_source = replace(valid_risk_input, mark_price_source=None)
    report = assess_futures_position_risk(missing_source)
    assert not report.allowed
    assert report.status == "UNKNOWN"
    assert any("mark-price source" in reason for reason in report.reasons)

    stale = replace(valid_risk_input, mark_fetched_at=datetime.now(UTC) - timedelta(seconds=60))
    stale_report = assess_futures_position_risk(stale)
    assert not stale_report.allowed
    assert stale_report.status == "UNKNOWN"
    assert any("mark-price data is stale" in reason for reason in stale_report.reasons)


def test_paper_futures_entry_requires_matching_direction(valid_risk_input, tmp_path):
    from atlas.execution.paper import PaperTradingEngine
    from atlas.trading.ledger import PaperLedger
    from atlas.trading.models import TradeSignal

    now = datetime.now(UTC)
    ledger = PaperLedger(tmp_path / "futures-direction-gate.sqlite")
    engine = PaperTradingEngine(
        ledger, PersistentKillSwitch(tmp_path / "isolated-kill-switch.json")
    )
    signal = TradeSignal("BTCUSDT", "15m", now, Direction.LONG, 0.8, 100, 95, 110)
    risk = assess_futures_position_risk(
        replace(
            valid_risk_input,
            direction=Direction.SHORT,
            exchange_liquidation_price=120,
            liquidation_price_source="exchange",
        )
    )
    blocked = engine.process_futures(signal, current_price=100, mark_price=100, risk_report=risk)
    assert blocked.action.value == "BLOCKED"
    assert "direction mismatch" in blocked.reason
    ledger.close()


@pytest.mark.parametrize(
    "changes",
    [
        {"mark_fetched_at": datetime(2026, 1, 1)},
        {"tier_fetched_at": datetime(2026, 1, 1)},
        {"now": datetime(2026, 1, 1)},
    ],
)
def test_futures_risk_rejects_naive_timestamps(valid_risk_input, changes):
    report = assess_futures_position_risk(replace(valid_risk_input, **changes))
    assert not report.allowed
    assert report.status == "UNKNOWN"


def test_one_x_long_reports_no_positive_liquidation_threshold(valid_risk_input):
    report = assess_futures_position_risk(
        replace(
            valid_risk_input,
            leverage=1.0,
            max_leverage=50.0,
            exchange_liquidation_price=None,
            liquidation_price_source=None,
        )
    )
    assert report.allowed
    assert report.status == "NORMAL"
    assert report.liquidation_price == 0.0
    assert report.liquidation_distance_pct == 100.0


def test_futures_risk_report_preserves_exchange_tier_provenance(valid_risk_input):
    report = assess_futures_position_risk(valid_risk_input)
    assert report.tier_fetched_at == valid_risk_input.tier_fetched_at
    assert report.max_tier_age_seconds == valid_risk_input.max_tier_age_seconds


def test_isolated_linear_liquidation_formula_includes_tier_deduction_and_extra_margin():
    from atlas.trading.futures_risk import estimate_isolated_linear_liquidation_price

    # Bybit's published USDT-linear isolated example: 1 BTC long at 40,000,
    # 50x leverage, 0.5% MMR, 3,000 USDT extra margin and 0.055% taker fee.
    liquidation = estimate_isolated_linear_liquidation_price(
        Direction.LONG, 40000, 1, 50, 0.005,
        extra_margin=3000, taker_fee_rate=0.00055,
    )
    assert liquidation == pytest.approx(36380.25, abs=0.02)


def test_isolated_linear_liquidation_formula_includes_maintenance_deduction():
    from atlas.trading.futures_risk import estimate_isolated_linear_liquidation_price

    without_deduction = estimate_isolated_linear_liquidation_price(
        Direction.LONG, 100, 1, 10, 0.005
    )
    with_deduction = estimate_isolated_linear_liquidation_price(
        Direction.LONG, 100, 1, 10, 0.005,
        maintenance_margin_deduction=5,
    )
    assert with_deduction < without_deduction


@pytest.mark.parametrize(
    "changes",
    [
        {"maintenance_margin_deduction": -1},
        {"extra_margin": float("nan")},
        {"taker_fee_rate": 1.0},
    ],
)
def test_futures_risk_rejects_invalid_margin_adjustments(valid_risk_input, changes):
    report = assess_futures_position_risk(replace(valid_risk_input, **changes))
    assert report.allowed is False
    assert report.status == "UNKNOWN"
