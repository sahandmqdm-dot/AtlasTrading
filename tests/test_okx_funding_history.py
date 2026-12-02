from datetime import UTC, datetime
from decimal import Decimal as D

import pytest

from atlas.market_data.okx import OKXMarketDataError, OKXMarketDataProvider


def ms(value: int) -> str:
    return str(value)


def test_fetch_realized_funding_history_uses_backward_cursor_and_sorts():
    provider = OKXMarketDataProvider()
    calls = []

    def fake_get(path, params=None):
        calls.append((path, dict(params or {})))
        if len(calls) == 1:
            return {
                "data": [
                    {"instId": "BTC-USDT-SWAP", "fundingTime": ms(3000), "realizedRate": "0.001"},
                    {"instId": "BTC-USDT-SWAP", "fundingTime": ms(2000), "realizedRate": "-0.0005"},
                ]
            }
        return {
            "data": [
                {"instId": "BTC-USDT-SWAP", "fundingTime": ms(1000), "realizedRate": "0.0002"}
            ]
        }

    provider._get_json = fake_get
    records = provider.fetch_funding_history(
        "BTCUSDT",
        datetime.fromtimestamp(1, tz=UTC),
        datetime.fromtimestamp(3, tz=UTC),
    )

    assert [record.timestamp.timestamp() for record in records] == [1, 2, 3]
    assert [record.rate for record in records] == [D("0.0002"), D("-0.0005"), D("0.001")]
    assert records[0].rate_kind == "realized"
    assert calls[0][0] == "/api/v5/public/funding-rate-history"
    assert calls[0][1]["after"] == "3001"
    assert calls[0][1]["limit"] == "400"
    assert calls[1][1]["after"] == "2000"


def test_funding_history_rejects_missing_realized_rate_and_symbol_mismatch():
    provider = OKXMarketDataProvider()
    provider._get_json = lambda *_args, **_kwargs: {
        "data": [
            {"instId": "BTC-USDT-SWAP", "fundingTime": "3000", "fundingRate": "0.01"}
        ]
    }
    with pytest.raises(OKXMarketDataError, match="realizedRate"):
        provider.fetch_funding_history(
            "BTCUSDT",
            datetime.fromtimestamp(1, tz=UTC),
            datetime.fromtimestamp(3, tz=UTC),
        )


def test_funding_history_rejects_invalid_time_ranges():
    provider = OKXMarketDataProvider()
    with pytest.raises(ValueError, match="timezone-aware"):
        provider.fetch_funding_history(
            "BTCUSDT",
            datetime(2026, 1, 1),
            datetime(2026, 1, 2, tzinfo=UTC),
        )
    with pytest.raises(ValueError, match="end"):
        provider.fetch_funding_history(
            "BTCUSDT",
            datetime.fromtimestamp(3, tz=UTC),
            datetime.fromtimestamp(1, tz=UTC),
        )


def test_funding_history_fails_if_page_limit_prevents_complete_range():
    provider = OKXMarketDataProvider()
    provider._get_json = lambda *_args, **_kwargs: {
        "data": [
            {"instId": "BTC-USDT-SWAP", "fundingTime": "3000", "realizedRate": "0.001"}
        ]
    }
    with pytest.raises(OKXMarketDataError, match="max_pages"):
        provider.fetch_funding_history(
            "BTCUSDT",
            datetime.fromtimestamp(1, tz=UTC),
            datetime.fromtimestamp(3, tz=UTC),
            max_pages=1,
        )
