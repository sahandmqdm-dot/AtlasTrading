from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas.analysis.forecast_evaluator import EvaluationStatus
from atlas.analysis.forecast_ledger import ForecastDirection, ForecastRecord
from atlas.analysis.forecast_store import ForecastStore
from atlas.analysis.historical_outcome_service import HistoricalOutcomeService
from atlas.market_data.base import OHLCV


def _forecast():
    return ForecastRecord(
        prediction_id="service-001", symbol="BTC-USDT-SWAP", timeframe="15m",
        source="okx", agent="trend", direction=ForecastDirection.LONG,
        strength=0.8, regime="trend_up",
        created_at=datetime(2026, 1, 1, 0, 15, tzinfo=UTC),
        horizon_bars=2, reference_price=Decimal("100"),
        strategy_version="v1",
        reference_candle_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
    )


def _bars():
    result = []
    for i, close in enumerate(("100", "100.5", "101")):
        price = Decimal(close)
        result.append(OHLCV(
            timestamp=datetime(2026, 1, 1, 0, 0, tzinfo=UTC) + timedelta(minutes=15*i),
            open=price, high=price, low=price, close=price,
            volume=Decimal("10"), symbol="BTC-USDT-SWAP",
            timeframe="15m", source="okx",
        ))
    return result


def test_service_fetches_exact_range_and_persists_ready_outcome(tmp_path):
    store = ForecastStore(tmp_path / "ledger.sqlite3")
    forecast = _forecast()
    store.save_forecast(forecast)
    calls = []

    def fetch_history(**kwargs):
        calls.append(kwargs)
        return _bars()

    service = HistoricalOutcomeService(fetch_history=fetch_history, store=store)
    result = service.evaluate(
        forecast, as_of=datetime(2026, 1, 1, 0, 45, tzinfo=UTC)
    )
    assert result.evaluation.status == EvaluationStatus.READY
    assert result.outcome_persisted is True
    assert calls == [{
        "symbol": forecast.symbol,
        "timeframe": forecast.timeframe,
        "start": forecast.reference_candle_at,
        "end": datetime(2026, 1, 1, 0, 30, tzinfo=UTC),
    }]
    _, outcomes = store.load_records()
    assert len(outcomes) == 1


def test_service_does_not_persist_pending_or_invalid_results(tmp_path):
    store = ForecastStore(tmp_path / "ledger.sqlite3")
    forecast = _forecast()
    store.save_forecast(forecast)
    service = HistoricalOutcomeService(fetch_history=lambda **_: _bars(), store=store)
    result = service.evaluate(
        forecast, as_of=datetime(2026, 1, 1, 0, 44, tzinfo=UTC)
    )
    assert result.evaluation.status == EvaluationStatus.PENDING
    assert result.outcome_persisted is False
    _, outcomes = store.load_records()
    assert outcomes == ()


def test_service_propagates_provider_failures_without_fabricating_missing_bars(tmp_path):
    store = ForecastStore(tmp_path / "ledger.sqlite3")
    forecast = _forecast()
    store.save_forecast(forecast)

    def unavailable(**_):
        raise TimeoutError("provider timed out")

    service = HistoricalOutcomeService(fetch_history=unavailable, store=store)
    try:
        service.evaluate(forecast, as_of=datetime(2026, 1, 1, 1, tzinfo=UTC))
    except TimeoutError as exc:
        assert "timed out" in str(exc)
    else:
        raise AssertionError("provider failure must propagate")
    _, outcomes = store.load_records()
    assert outcomes == ()


def test_from_provider_uses_native_range_fetcher_end_to_end(tmp_path):
    from atlas.market_data.base import MarketDataProvider, ProviderCapabilities

    class NativeRangeProvider(MarketDataProvider):
        name = "okx"

        def __init__(self):
            self.range_calls = []
            self.recent_calls = []

        def capabilities(self):
            return ProviderCapabilities(futures_ohlcv=True)

        def fetch_ohlcv(self, symbol, timeframe, limit=200):
            self.recent_calls.append((symbol, timeframe, limit))
            raise AssertionError("native historical range should be preferred")

        def fetch_ohlcv_range(self, symbol, timeframe, start, end):
            self.range_calls.append((symbol, timeframe, start, end))
            return _bars()

    store = ForecastStore(tmp_path / "ledger.sqlite3")
    forecast = _forecast()
    store.save_forecast(forecast)
    provider = NativeRangeProvider()
    service = HistoricalOutcomeService.from_provider(provider=provider, store=store)

    result = service.evaluate(
        forecast, as_of=datetime(2026, 1, 1, 0, 45, tzinfo=UTC)
    )

    assert result.evaluation.status == EvaluationStatus.READY
    assert result.outcome_persisted is True
    assert len(provider.range_calls) == 1
    assert provider.recent_calls == []
    assert provider.range_calls[0] == (
        forecast.symbol,
        forecast.timeframe,
        forecast.reference_candle_at,
        datetime(2026, 1, 1, 0, 30, tzinfo=UTC),
    )
