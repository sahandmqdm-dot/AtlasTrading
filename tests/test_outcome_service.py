from datetime import UTC, datetime
from decimal import Decimal

import pytest

from atlas.ai.outcome_service import run_provider_outcome_cycle
from atlas.ai.prediction_journal import PredictionJournal
from atlas.market_data.base import OHLCV, MarketDataProvider, ProviderCapabilities


class FakeProvider(MarketDataProvider):
    def __init__(self, name, rows=None, error=None, futures=True):
        self.name, self.rows, self.error = name, rows or [], error
        self.futures = futures
        self.calls = []

    def capabilities(self):
        return ProviderCapabilities(futures_ohlcv=self.futures)

    def fetch_ohlcv(self, symbol, timeframe, limit=200):
        self.calls.append((symbol, timeframe, limit))
        if self.error:
            raise self.error
        return self.rows[:limit]


def _candles(provider="p1", symbol="BTCUSDT", timeframe="15m", stamps=(900000, 1800000)):
    return [OHLCV(datetime.fromtimestamp(ts / 1000, UTC), Decimal("100"),
                   Decimal("103"), Decimal("99"), Decimal("102"), Decimal("10"),
                   symbol, timeframe, provider) for ts in stamps]


def _record(journal, symbol="BTCUSDT", timeframe="15m", created=900, horizon=1):
    return journal.record(symbol=symbol, timeframe=timeframe, horizon_bars=horizon,
        agent="trend", provider="gemini", model="mock", side="LONG", confidence=.7,
        entry_close=100, context={"symbol": symbol}, created_ts=created)


def test_provider_cycle_fetches_and_resolves_closed_candles(tmp_path):
    journal = PredictionJournal(tmp_path / "j.db")
    _record(journal)
    provider = FakeProvider("p1", _candles())
    report = run_provider_outcome_cycle(journal, [provider], now_ms=2700000)
    assert report["resolved"] == 1
    assert report["provider_by_market"] == {"BTCUSDT/15m": "p1"}
    assert provider.calls[0][0] == "BTCUSDT"


def test_provider_failover_per_market(tmp_path):
    journal = PredictionJournal(tmp_path / "j.db")
    _record(journal)
    bad = FakeProvider("bad", error=RuntimeError("blocked"))
    good = FakeProvider("good", _candles(provider="good"))
    report = run_provider_outcome_cycle(journal, [bad, good], now_ms=2700000)
    assert report["resolved"] == 1
    assert len(bad.calls) == 1 and len(good.calls) == 1


def test_provider_service_filters_open_candles(tmp_path):
    journal = PredictionJournal(tmp_path / "j.db")
    _record(journal)
    provider = FakeProvider("p1", _candles(stamps=(900000, 1800000)))
    report = run_provider_outcome_cycle(journal, [provider], now_ms=1799999)
    assert report["resolved"] == 0
    assert report["waiting_for_data"] == 1


def test_provider_service_rejects_bad_symbol_and_fails_over(tmp_path):
    journal = PredictionJournal(tmp_path / "j.db")
    _record(journal)
    bad = FakeProvider("bad", _candles(symbol="ETHUSDT", provider="bad"))
    good = FakeProvider("good", _candles(provider="good"))
    report = run_provider_outcome_cycle(journal, [bad, good], now_ms=2700000)
    assert report["resolved"] == 1
    assert report["provider_by_market"]["BTCUSDT/15m"] == "good"


def test_okx_symbol_mapping_and_provider_validation(tmp_path):
    journal = PredictionJournal(tmp_path / "j.db")
    _record(journal)
    okx = FakeProvider("okx", _candles(provider="okx"))
    report = run_provider_outcome_cycle(journal, [okx], now_ms=2700000)
    assert report["resolved"] == 1
    assert okx.calls[0][0] == "BTC-USDT-SWAP"
    with pytest.raises(ValueError):
        run_provider_outcome_cycle(journal, [], now_ms=2700000)


def test_default_provider_chain_is_public_linear_only():
    from atlas.ai.outcome_service import build_public_futures_providers
    providers = build_public_futures_providers(timeout_seconds=2)
    assert [provider.name for provider in providers] == ["bitget", "okx", "bybit"]
    assert all(provider.capabilities().futures_ohlcv for provider in providers)
    with pytest.raises(ValueError):
        build_public_futures_providers(timeout_seconds=0)


def test_venue_origin_forecast_uses_matching_exchange_only(tmp_path):
    journal = PredictionJournal(tmp_path / "venue.db")
    journal.record(symbol="BTCUSDT", timeframe="15m", horizon_bars=1,
        agent="trend", provider="bybit:linear", model="mock", side="LONG",
        confidence=.7, entry_close=100, context={}, created_ts=900)
    bitget = FakeProvider("bitget", _candles(provider="bitget"))
    bybit = FakeProvider("bybit", _candles(provider="bybit"))
    report = run_provider_outcome_cycle(journal, [bitget, bybit], now_ms=2700000)
    assert report["resolved"] == 1
    assert bitget.calls == []
    assert bybit.calls[0][0] == "BTCUSDT"
    assert report["provider_by_market"]["BTCUSDT/15m@bybit:linear"] == "bybit"


def test_venue_origin_forecast_waits_instead_of_cross_venue_resolution(tmp_path):
    journal = PredictionJournal(tmp_path / "venue-missing.db")
    journal.record(symbol="BTCUSDT", timeframe="15m", horizon_bars=1,
        agent="trend", provider="bybit:linear", model="mock", side="LONG",
        confidence=.7, entry_close=100, context={}, created_ts=900)
    bitget = FakeProvider("bitget", _candles(provider="bitget"))
    report = run_provider_outcome_cycle(journal, [bitget], now_ms=2700000)
    assert report["resolved"] == 0
    assert report["waiting_for_data"] == 1
    assert bitget.calls == []
    assert report["fetch_error_count"] == 1
