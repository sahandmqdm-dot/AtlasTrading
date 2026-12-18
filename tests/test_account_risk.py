from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.account.risk import AccountRiskInput, assess_account_risk


def make_input(**overrides):
    now = datetime.now(UTC)
    values = {
        "account_snapshot_id": "account-1",
        "market_snapshot_id": "market-1",
        "source": "exchange-private-readonly",
        "account_payload_sha256": "a" * 64,
        "as_of": now,
        "margin_mode": "ISOLATED",
        "position_side": "LONG",
        "account_equity": Decimal("1000"),
        "available_margin": Decimal("500"),
        "initial_margin": Decimal("100"),
        "maintenance_margin": Decimal("20"),
        "fee_reserve": Decimal("2"),
        "mark_price": Decimal("100"),
        "liquidation_price": Decimal("94"),
        "max_age_seconds": 30,
    }
    values.update(overrides)
    return AccountRiskInput(**values), now


def test_account_risk_normal_requires_verified_source_liquidation_inputs():
    data, now = make_input()
    result = assess_account_risk(data, reference_time=now)
    assert result.valid
    assert result.status == "NORMAL"
    assert result.liquidation_distance_bps == Decimal("600.00")
    assert result.equity_buffer == Decimal("978")
    assert result.risk_gate_passed


@pytest.mark.parametrize(
    ("liquidation", "status", "passed"),
    [
        ("99.5", "LIQUIDATION_NEAR", False),
        ("98", "CRITICAL", False),
        ("96", "WARNING", False),
        ("94", "NORMAL", True),
    ],
)
def test_long_liquidation_distance_tiers(liquidation, status, passed):
    data, now = make_input(liquidation_price=Decimal(liquidation))
    result = assess_account_risk(data, reference_time=now)
    assert result.status == status
    assert result.risk_gate_passed is passed


def test_short_position_uses_opposite_liquidation_side():
    data, now = make_input(
        position_side="SHORT",
        mark_price=Decimal("100"),
        liquidation_price=Decimal("104"),
    )
    result = assess_account_risk(data, reference_time=now)
    assert result.valid
    assert result.status == "WARNING"
    assert result.liquidation_distance_bps == Decimal("400")


def test_missing_or_invalid_account_evidence_fails_closed():
    data, now = make_input(available_margin=None)
    result = assess_account_risk(data, reference_time=now)
    assert not result.valid
    assert result.status == "UNKNOWN"
    assert not result.risk_gate_passed
    assert "AVAILABLE_MARGIN_INVALID" in result.reasons


def test_stale_future_and_naive_snapshots_are_rejected():
    data, now = make_input(as_of=datetime.now(UTC) - timedelta(seconds=60))
    assert "ACCOUNT_SNAPSHOT_STALE" in assess_account_risk(data, reference_time=now).reasons
    data, now = make_input(as_of=datetime.now(UTC) + timedelta(seconds=10))
    assert "ACCOUNT_SNAPSHOT_FROM_FUTURE" in assess_account_risk(data, reference_time=now).reasons
    data, now = make_input(as_of=datetime.now())
    assert "TIMESTAMP_INVALID" in assess_account_risk(data, reference_time=now).reasons


def test_cross_margin_and_initial_margin_over_equity_fail_closed():
    data, now = make_input(margin_mode="CROSS")
    result = assess_account_risk(data, reference_time=now)
    assert not result.valid
    assert "MARGIN_MODE_UNSUPPORTED" in result.reasons
    data, now = make_input(initial_margin=Decimal("1001"))
    result = assess_account_risk(data, reference_time=now)
    assert not result.valid
    assert "INITIAL_MARGIN_EXCEEDS_EQUITY" in result.reasons


def test_insufficient_equity_or_available_margin_blocks_risk_gate():
    data, now = make_input(account_equity=Decimal("20"), initial_margin=Decimal("10"))
    result = assess_account_risk(data, reference_time=now)
    assert result.status == "CRITICAL"
    assert not result.risk_gate_passed
    data, now = make_input(available_margin=Decimal("0"))
    result = assess_account_risk(data, reference_time=now)
    assert result.status == "CRITICAL"
    assert "NO_AVAILABLE_MARGIN" in result.reasons


def test_float_nan_bool_and_bad_max_age_are_rejected():
    for invalid in (1.0, Decimal("NaN"), True):
        data, now = make_input(account_equity=invalid)
        assert not assess_account_risk(data, reference_time=now).valid
    data, now = make_input(max_age_seconds=True)
    assert "MAX_AGE_INVALID" in assess_account_risk(data, reference_time=now).reasons
