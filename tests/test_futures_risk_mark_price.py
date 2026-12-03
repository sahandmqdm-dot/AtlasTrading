from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from atlas.risk.kernel import size_futures_position


def _args(now):
    return dict(
        equity=D("10000"), entry=D("100"), stop=D("95"),
        mark_price=D("99.9"),
        mark_source_timestamp=now - timedelta(seconds=1),
        mark_received_timestamp=now,
        symbol="BTCUSDT", expected_symbol="BTCUSDT", now=now,
    )


def test_futures_sizing_requires_valid_mark_price():
    now = datetime.now(timezone.utc)
    result = size_futures_position(**{**_args(now), "mark_price": None})
    assert not result.approved
    assert result.sizing is None
    assert "Mark Price" in result.reasons[0]


def test_futures_sizing_blocks_stale_mark_price():
    now = datetime.now(timezone.utc)
    args = _args(now)
    args["mark_source_timestamp"] = now - timedelta(seconds=10)
    result = size_futures_position(**args)
    assert not result.approved
    assert result.sizing is None


def test_futures_sizing_allows_fresh_mark_and_returns_sizing():
    now = datetime.now(timezone.utc)
    result = size_futures_position(**_args(now))
    assert result.approved
    assert result.sizing is not None
    assert result.mark_quality.valid


def test_futures_sizing_blocks_symbol_mismatch():
    now = datetime.now(timezone.utc)
    args = _args(now)
    args["symbol"] = "ETHUSDT"
    result = size_futures_position(**args)
    assert not result.approved
    assert result.sizing is None
