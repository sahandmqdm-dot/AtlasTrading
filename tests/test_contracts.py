from datetime import datetime, timedelta, timezone
from decimal import Decimal
import pytest
from atlas.contracts.market_data import CandleContract, detect_gaps
from atlas.contracts.requirements import DataRequirement, StrategyRequirements, validate_requirements


def candle(**changes):
    base = dict(timestamp=datetime.now(timezone.utc), symbol="BTC-USDT-SWAP", timeframe="5m", source="okx",
                 open=Decimal("100"), high=Decimal("105"), low=Decimal("95"), close=Decimal("101"), volume=Decimal("2"))
    base.update(changes)
    return CandleContract(**base)


def test_contract_accepts_valid_candle():
    assert candle().close == Decimal("101")


@pytest.mark.parametrize("changes", [
    {"high": Decimal("90")},
    {"open": Decimal("106")},
    {"close": Decimal("94")},
    {"low": Decimal("102")},
    {"volume": Decimal("-1")},
    {"close": Decimal("NaN")},
    {"volume": Decimal("Infinity")},
    {"symbol": ""},
])
def test_invalid_candle_contract_rejected(changes):
    with pytest.raises(ValueError):
        candle(**changes)


def test_naive_timestamp_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        candle(timestamp=datetime(2026, 1, 1))


def test_gap_detection_reports_gap_without_rejecting_series():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    report = detect_gaps([start, start + timedelta(minutes=5), start + timedelta(minutes=20)], interval=timedelta(minutes=5))
    assert report.has_gaps
    assert report.gaps[0][2] == timedelta(minutes=10)


def test_gap_detection_rejects_unsorted_timestamps():
    start = datetime.now(timezone.utc)
    with pytest.raises(ValueError, match="strictly increasing"):
        detect_gaps([start, start - timedelta(minutes=1)], interval=timedelta(minutes=1))


def test_strategy_requirements_gate_missing_derivatives_only_for_that_strategy():
    req = StrategyRequirements("funding_strategy", required=frozenset({DataRequirement.FUNDING_RATE, DataRequirement.MARK_PRICE}))
    missing = validate_requirements(req, {"funding_rate": None, "mark_price": Decimal("100")})
    assert not missing.allowed
    assert missing.missing == (DataRequirement.FUNDING_RATE,)
    ready = validate_requirements(req, {"funding_rate": Decimal("0.001"), "mark_price": Decimal("100")})
    assert ready.allowed


def test_strategy_requirements_reject_invalid_configuration():
    with pytest.raises(ValueError, match="strategy_id"):
        StrategyRequirements("   ")
    with pytest.raises(TypeError, match="frozensets"):
        StrategyRequirements("invalid", required={DataRequirement.FUNDING_RATE})
    with pytest.raises(TypeError, match="DataRequirement"):
        StrategyRequirements("invalid", required=frozenset({"funding_rate"}))


def test_strategy_requirements_reject_non_mapping_context():
    req = StrategyRequirements("funding_strategy")
    with pytest.raises(TypeError, match="mapping"):
        validate_requirements(req, None)
