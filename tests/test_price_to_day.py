from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json

import pytest

from atlas.market_data.price_to_day import PriceToDayError, fetch_usd_irr


class _Response:
    status = 200

    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return json.dumps(self.payload).encode()


def _payload(**overrides):
    data = {
        "success": True,
        "price": 2_872_000,
        "high": 2_890_000,
        "low": 2_852_000,
        "time": "2026-12-14T12:29:48.000Z",
    }
    data.update(overrides)
    return data


def test_fetch_normalizes_usd_irr_to_toman_and_preserves_source_timestamp(monkeypatch):
    import atlas.market_data.price_to_day as module

    source_time = datetime(2026, 12, 14, 12, 29, 48, tzinfo=UTC).timestamp()
    monkeypatch.setattr(module, "urlopen", lambda *_args, **_kwargs: _Response(_payload()))
    result = fetch_usd_irr(now=source_time + 60)

    assert Decimal(result["rate_irr_per_usd"]) == Decimal("2872000")
    assert Decimal(result["rate_toman_per_usd"]) == Decimal("287200")
    assert result["source_timestamp"] == source_time
    assert result["age_seconds"] == 60
    assert result["status"] == "fresh"
    assert result["market"] == "USD/IRR"


def test_old_quote_is_flagged_stale_not_silently_relabelled_fresh(monkeypatch):
    import atlas.market_data.price_to_day as module

    monkeypatch.setattr(module, "urlopen", lambda *_args, **_kwargs: _Response(_payload()))
    source_time = datetime(2026, 12, 14, 12, 29, 48, tzinfo=UTC).timestamp()
    result = fetch_usd_irr(now=source_time + 7 * 3600)
    assert result["status"] == "stale"
    assert result["stale"] is True


@pytest.mark.parametrize("overrides", [
    {"success": False},
    {"price": 0},
    {"price": "NaN"},
    {"high": 1},
    {"time": "not-a-time"},
    {"time": "2026-12-14T12:29:48"},
])
def test_invalid_response_rejected(monkeypatch, overrides):
    import atlas.market_data.price_to_day as module

    monkeypatch.setattr(module, "urlopen", lambda *_args, **_kwargs: _Response(_payload(**overrides)))
    with pytest.raises(PriceToDayError):
        fetch_usd_irr(now=1_797_260_000)


def test_collector_persists_usd_separately_from_usdt(monkeypatch, tmp_path):
    import atlas.market_data.iran_fx as iran_fx
    import atlas.market_data.price_to_day as usd_fx
    from atlas.market_data.fx_collector import collect_once
    from atlas.market_data.fx_history import FXHistoryStore

    monkeypatch.setattr(iran_fx, "fetch_iran_fx", lambda: {
        "status": "multi_source", "rate_toman": 301000, "source_count": 2,
        "received_at": 2000, "timestamp": 2000, "stale": False,
        "sources": [
            {"provider": "A", "rate_toman": 300900, "timestamp": None, "basis": "book"},
            {"provider": "B", "rate_toman": 301100, "timestamp": None, "basis": "book"},
        ],
    })
    monkeypatch.setattr(usd_fx, "fetch_usd_irr", lambda: {
        "status": "fresh", "stale": False, "rate_toman_per_usd": "287200",
        "source_timestamp": 1900, "received_timestamp": 2000,
        "source_time": "test-time", "basis": "PriceToDay USD/IRR",
    })

    result = collect_once(tmp_path / "fx.sqlite")
    store = FXHistoryStore(tmp_path / "fx.sqlite")
    assert result["usd_irr_status"] == "fresh"
    assert store.count(market="USDT") == 3
    assert store.count(market="USD") == 1
    assert store.latest("PriceToDay", "USD")["price_toman"] == 287200


def test_collector_does_not_persist_stale_usd_reference(monkeypatch, tmp_path):
    import atlas.market_data.iran_fx as iran_fx
    import atlas.market_data.price_to_day as usd_fx
    from atlas.market_data.fx_collector import collect_once
    from atlas.market_data.fx_history import FXHistoryStore

    monkeypatch.setattr(iran_fx, "fetch_iran_fx", lambda: {
        "status": "unavailable", "rate_toman": None, "source_count": 0,
        "received_at": 2000, "timestamp": 2000, "stale": True, "sources": [],
    })
    monkeypatch.setattr(usd_fx, "fetch_usd_irr", lambda: {
        "status": "stale", "stale": True, "rate_toman_per_usd": "287200",
        "source_timestamp": 1000, "received_timestamp": 2000,
        "source_time": "old", "basis": "PriceToDay USD/IRR",
    })
    result = collect_once(tmp_path / "fx-stale.sqlite")
    store = FXHistoryStore(tmp_path / "fx-stale.sqlite")
    assert result["usd_irr_status"] == "stale"
    assert store.count(market="USD") == 0
