from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from atlas.market_data.futures_quality import validate_mark_price


def test_valid_fresh_mark_price_passes():
    now = datetime.now(timezone.utc)
    report = validate_mark_price(
        mark_price=D("100"), source_timestamp=now - timedelta(seconds=1),
        received_timestamp=now, symbol="BTCUSDT", expected_symbol="BTCUSDT", now=now,
    )
    assert report.valid


def test_missing_or_invalid_mark_price_fails_closed():
    now = datetime.now(timezone.utc)
    report = validate_mark_price(
        mark_price=None, source_timestamp=now, received_timestamp=now,
        symbol="BTCUSDT", expected_symbol="BTCUSDT", now=now,
    )
    assert not report.valid
    assert "mark_price must be a finite positive Decimal" in report.errors


def test_stale_mark_price_fails():
    now = datetime.now(timezone.utc)
    report = validate_mark_price(
        mark_price=D("100"), source_timestamp=now - timedelta(seconds=6),
        received_timestamp=now, symbol="BTCUSDT", expected_symbol="BTCUSDT", now=now,
    )
    assert not report.valid
    assert "mark price is stale" in report.errors


def test_symbol_mismatch_fails():
    now = datetime.now(timezone.utc)
    report = validate_mark_price(
        mark_price=D("100"), source_timestamp=now, received_timestamp=now,
        symbol="ETHUSDT", expected_symbol="BTCUSDT", now=now,
    )
    assert not report.valid
