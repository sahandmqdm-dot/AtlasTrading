from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from atlas.risk.futures_margin import (
    LinearContractSpec,
    LiquidationStatus,
    MaintenanceMarginTier,
    PositionSide,
    assess_isolated_linear_liquidation,
)


@pytest.fixture
def spec():
    return LinearContractSpec(
        symbol="BTCUSDT", quote_currency="USDT",
        contract_multiplier=D("1"), quantity_step=D("0.001"),
        min_quantity=D("0.001"), max_leverage=D("50"),
    )


@pytest.fixture
def tier():
    return MaintenanceMarginTier(
        min_notional=D("0"), max_notional=D("100000"),
        maintenance_margin_rate=D("0.005"),
        maintenance_amount=D("0"), max_leverage=D("25"),
    )


def _fresh_mark():
    now = datetime.now(timezone.utc)
    return {
        "mark_source_timestamp": now - timedelta(seconds=1),
        "mark_received_timestamp": now,
        "symbol": "BTCUSDT",
        "now": now,
    }


def test_long_and_short_liquidation_prices_are_on_correct_sides(spec, tier):
    long = assess_isolated_linear_liquidation(
        spec=spec, tier=tier, side=PositionSide.LONG, quantity=D("1"),
        entry_price=D("100"), mark_price=D("100"), leverage=D("10"),
        **_fresh_mark(),
    )
    short = assess_isolated_linear_liquidation(
        spec=spec, tier=tier, side=PositionSide.SHORT, quantity=D("1"),
        entry_price=D("100"), mark_price=D("100"), leverage=D("10"),
        **_fresh_mark(),
    )
    assert long.liquidation_price < D("100")
    assert short.liquidation_price > D("100")
    # At roughly 9.5% distance, the default 10% warning threshold applies.
    assert long.status == short.status == LiquidationStatus.WARNING


def test_mark_price_drives_liquidation_distance_status(spec, tier):
    result = assess_isolated_linear_liquidation(
        spec=spec, tier=tier, side=PositionSide.LONG, quantity=D("1"),
        entry_price=D("100"), mark_price=D("92"), leverage=D("10"),
        **_fresh_mark(),
    )
    assert result.status in {
        LiquidationStatus.WARNING,
        LiquidationStatus.CRITICAL,
        LiquidationStatus.LIQUIDATION_NEAR,
    }


def test_blocks_leverage_above_tier_maximum(spec, tier):
    with pytest.raises(ValueError, match="tier"):
        assess_isolated_linear_liquidation(
            spec=spec, tier=tier, side=PositionSide.LONG, quantity=D("1"),
            entry_price=D("100"), mark_price=D("100"), leverage=D("30"),
            **_fresh_mark(),
        )


def test_blocks_quantity_not_aligned_to_contract_step(spec, tier):
    with pytest.raises(ValueError, match="quantity"):
        assess_isolated_linear_liquidation(
            spec=spec, tier=tier, side=PositionSide.LONG, quantity=D("0.0015"),
            entry_price=D("100"), mark_price=D("100"), leverage=D("10"),
            **_fresh_mark(),
        )


def test_blocks_notional_outside_supplied_tier(spec):
    small_tier = MaintenanceMarginTier(
        min_notional=D("0"), max_notional=D("50"),
        maintenance_margin_rate=D("0.005"),
        maintenance_amount=D("0"), max_leverage=D("10"),
    )
    with pytest.raises(ValueError, match="outside"):
        assess_isolated_linear_liquidation(
            spec=spec, tier=small_tier, side=PositionSide.LONG, quantity=D("1"),
            entry_price=D("100"), mark_price=D("100"), leverage=D("5"),
            **_fresh_mark(),
        )


def test_rejects_cross_margin_until_supported():
    with pytest.raises(ValueError, match="isolated"):
        LinearContractSpec(
            symbol="BTCUSDT", quote_currency="USDT",
            contract_multiplier=D("1"), quantity_step=D("0.001"),
            min_quantity=D("0.001"), max_leverage=D("50"), margin_mode="cross",
        )


def test_rejects_stale_mark_price(spec, tier):
    now = datetime.now(timezone.utc)
    with pytest.raises(ValueError, match="stale"):
        assess_isolated_linear_liquidation(
            spec=spec, tier=tier, side=PositionSide.LONG, quantity=D("1"),
            entry_price=D("100"), mark_price=D("100"),
            mark_source_timestamp=now - timedelta(seconds=20),
            mark_received_timestamp=now, symbol="BTCUSDT", now=now,
            leverage=D("10"),
        )
