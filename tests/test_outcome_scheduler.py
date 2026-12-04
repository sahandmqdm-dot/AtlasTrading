import pytest

from atlas.ai.outcome_scheduler import resolve_pending
from atlas.ai.prediction_journal import PredictionJournal


def _record(journal, *, symbol="BTCUSDT", timeframe="15m", horizon=1, created=900):
    return journal.record(
        symbol=symbol, timeframe=timeframe, horizon_bars=horizon, agent="trend",
        provider="test", model="mock", side="LONG", confidence=0.7,
        entry_close=100, context={"symbol": symbol}, created_ts=created,
    )


def test_scheduler_resolves_closed_horizon_idempotently(tmp_path):
    journal = PredictionJournal(tmp_path / "journal.db")
    _record(journal)
    batches = {("BTCUSDT", "15m"): [{"timestamp_ms": 900000, "close": 102}]}
    first = resolve_pending(journal, batches, now_ms=1800000)
    second = resolve_pending(journal, batches, now_ms=1800000)
    assert first["resolved"] == 1
    assert second["examined"] == 0 and second["resolved"] == 0


def test_scheduler_waits_when_market_batch_missing_or_horizon_open(tmp_path):
    journal = PredictionJournal(tmp_path / "journal.db")
    _record(journal, symbol="BTCUSDT")
    _record(journal, symbol="ETHUSDT")
    report = resolve_pending(journal, {
        ("BTCUSDT", "15m"): [{"timestamp_ms": 900000, "close": 101}],
    }, now_ms=1000000)
    assert report["waiting_for_data"] == 1
    assert report["waiting_for_horizon"] == 1
    assert report["resolved"] == 0


def test_scheduler_isolates_market_data_gap(tmp_path):
    journal = PredictionJournal(tmp_path / "journal.db")
    _record(journal, symbol="BTCUSDT")
    _record(journal, symbol="ETHUSDT")
    report = resolve_pending(journal, {
        ("BTCUSDT", "15m"): [
            {"timestamp_ms": 1800000, "close": 101},
        ],
        ("ETHUSDT", "15m"): [
            {"timestamp_ms": 900000, "close": 101},
        ],
    }, now_ms=3000000)
    assert report["error_count"] == 1
    assert report["resolved"] == 1
    remaining = journal.pending()
    assert len(remaining) == 1
    assert remaining[0]["symbol"] == "BTCUSDT"


def test_scheduler_validates_batch_and_limit(tmp_path):
    journal = PredictionJournal(tmp_path / "journal.db")
    with pytest.raises(ValueError):
        resolve_pending(journal, [])
    with pytest.raises(ValueError):
        journal.pending(limit=0)
