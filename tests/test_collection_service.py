from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV
from atlas.research.collection_service import OHLCVCollectionService


class FakeProvider:
    name = "fake-bybit"

    def __init__(self, candles):
        self.candles = candles
        self.calls = []

    def fetch_ohlcv(self, symbol, timeframe, limit=200, *, start_time_ms=None, end_time_ms=None):
        self.calls.append((start_time_ms, end_time_ms, limit))
        rows = [
            c for c in self.candles
            if (start_time_ms is None or int(c.timestamp.timestamp() * 1000) >= start_time_ms)
            and (end_time_ms is None or int(c.timestamp.timestamp() * 1000) <= end_time_ms)
        ]
        return rows[-limit:]


def _candles(count=10, *, start=None, missing=()):
    start = start or datetime(2026, 12, 14, 0, 0, tzinfo=UTC)
    rows = []
    for index in range(count):
        if index in missing:
            continue
        ts = start + timedelta(minutes=index)
        rows.append(OHLCV(
            ts, Decimal("100"), Decimal("102"), Decimal("99"), Decimal("101"),
            Decimal("5"), "BTCUSDT", "1m", "bybit",
        ))
    return rows


def test_backfill_resumes_checkpoint_and_keeps_live_independent(tmp_path):
    candles = _candles(10)
    provider = FakeProvider(candles)
    service = OHLCVCollectionService(
        tmp_path / "data.sqlite", tmp_path / "state.sqlite",
        provider=provider, clock=lambda: datetime(2026, 12, 14, 1, 0, tzinfo=UTC).timestamp(),
    )
    start, end = candles[0].timestamp, candles[-1].timestamp
    first = service.historical_backfill("BTCUSDT", "1m", start_at=start, end_at=end, page_limit=3, max_pages=1)
    assert first["status"] == "IN_PROGRESS"
    # Simulate process restart: checkpoint and dataset are reopened from disk.
    restarted = OHLCVCollectionService(
        tmp_path / "data.sqlite", tmp_path / "state.sqlite",
        provider=provider, clock=lambda: datetime(2026, 12, 14, 1, 0, tzinfo=UTC).timestamp(),
    )
    second = restarted.historical_backfill("BTCUSDT", "1m", start_at=start, end_at=end, page_limit=3, max_pages=10)
    assert second["status"] == "COMPLETED"
    assert second["coverage"]["coverage_pct"] == 100
    assert second["live_collection_independent"] is True
    live = restarted.live_once("BTCUSDT", "1m", limit=10)
    assert live["mode"] == "LIVE_INCREMENTAL"
    assert live["status"] == "RUNNING"
    import sqlite3
    with sqlite3.connect(tmp_path / "state.sqlite") as db:
        state = db.execute("SELECT last_closed_ms,last_success_at,last_error_type FROM live_state WHERE symbol='BTCUSDT' AND timeframe='1m'").fetchone()
    assert state is not None and state[0] is not None and state[1] is not None and state[2] is None



def test_live_collection_certifies_latest_ohlcv_and_persists_lineage(tmp_path):
    from dataclasses import replace

    now = datetime.now(UTC).replace(second=0, microsecond=0)
    candle_time = now - timedelta(minutes=2)
    candle = _candles(1, start=candle_time)[0]
    candle = replace(
        candle,
        received_at=now - timedelta(minutes=1),
        processed_at=now,
        timestamp_precision="ms",
        timestamp_semantics="CANDLE_OPEN_TIME",
        source_clock="TEST_CANDLE_OPEN_TIME",
        raw_payload_hash="feedface",
    )
    service = OHLCVCollectionService(
        tmp_path / "data.sqlite", tmp_path / "state.sqlite",
        provider=FakeProvider([candle]),
        clock=lambda: now.timestamp(),
    )
    result = service.live_once("BTCUSDT", "1m", limit=1)
    assert result["pit_eligible"] is True
    assert result["temporal_integrity"]["state"] == "PASS"
    persisted = service.dataset.get_observations("BTCUSDT", "1m")
    assert len(persisted) == 1
    assert persisted[0]["source_clock"] == "TEST_CANDLE_OPEN_TIME"
    assert persisted[0]["raw_payload_hash"] == "feedface"


def test_live_collection_keeps_raw_bar_but_blocks_pit_without_provenance(tmp_path):
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    candle = _candles(1, start=now - timedelta(minutes=2))[0]
    service = OHLCVCollectionService(
        tmp_path / "data.sqlite", tmp_path / "state.sqlite",
        provider=FakeProvider([candle]),
        clock=lambda: now.timestamp(),
    )
    result = service.live_once("BTCUSDT", "1m", limit=1)
    assert result["added"] == 1
    assert result["pit_eligible"] is False
    assert result["temporal_integrity"]["state"] == "BLOCKED"
    assert len(service.dataset.get_candles("BTCUSDT", "1m")) == 1


def test_backfill_refuses_changed_range_without_new_state_db(tmp_path):
    candles = _candles(5)
    service = OHLCVCollectionService(
        tmp_path / "data.sqlite", tmp_path / "state.sqlite",
        provider=FakeProvider(candles),
        clock=lambda: datetime(2026, 12, 14, 1, 0, tzinfo=UTC).timestamp(),
    )
    service.historical_backfill("BTCUSDT", "1m", start_at=candles[0].timestamp, end_at=candles[-1].timestamp)
    with pytest.raises(ValueError, match="differs from persisted checkpoint"):
        service.historical_backfill("BTCUSDT", "1m", start_at=candles[0].timestamp - timedelta(minutes=1), end_at=candles[-1].timestamp)


def test_live_collection_recovers_missing_recent_candle(tmp_path):
    candles = _candles(8, missing=(3,))
    provider = FakeProvider(candles)
    service = OHLCVCollectionService(
        tmp_path / "data.sqlite", tmp_path / "state.sqlite",
        provider=provider,
        clock=lambda: datetime(2026, 12, 14, 1, 0, tzinfo=UTC).timestamp(),
    )
    service.dataset.add_candles([c for c in candles if c.timestamp.minute != 3])
    # The provider still lacks the missing interval: recovery reports it honestly.
    report = service.recover_recent_gaps("BTCUSDT", "1m")
    assert report["gaps_found"] == 1
    assert report["missing_unresolved"] == 1
    assert report["status"] == "GAPS_REMAIN"


def test_backfill_requires_timezone_aware_and_nonfuture_range(tmp_path):
    service = OHLCVCollectionService(tmp_path / "data.sqlite", tmp_path / "state.sqlite", provider=FakeProvider([]))
    with pytest.raises(ValueError, match="timezone-aware"):
        service.historical_backfill("BTCUSDT", "1m", start_at=datetime(2026, 1, 1), end_at=datetime(2026, 1, 2, tzinfo=UTC))


def test_gap_recovery_fills_missing_bar_when_provider_has_it(tmp_path):
    full = _candles(8)
    stored = [c for c in full if c.timestamp.minute != 3]
    service = OHLCVCollectionService(
        tmp_path / "data.sqlite", tmp_path / "state.sqlite",
        provider=FakeProvider(full),
        clock=lambda: datetime(2026, 12, 14, 1, 0, tzinfo=UTC).timestamp(),
    )
    service.dataset.add_candles(stored)
    report = service.recover_recent_gaps("BTCUSDT", "1m")
    assert report["candles_recovered"] == 1
    assert report["missing_unresolved"] == 0
    assert report["status"] == "HEALTHY"


def test_backfill_requires_timeframe_aligned_boundaries(tmp_path):
    candles = _candles(5)
    service = OHLCVCollectionService(tmp_path / "data.sqlite", tmp_path / "state.sqlite", provider=FakeProvider(candles))
    with pytest.raises(ValueError, match="align to UTC timeframe"):
        service.historical_backfill(
            "BTCUSDT", "1m", start_at=candles[0].timestamp + timedelta(seconds=1),
            end_at=candles[-1].timestamp,
        )


def test_state_database_handles_are_closed_after_operations(tmp_path):
    import shutil
    candles = _candles(4)
    folder = tmp_path / "removable"
    folder.mkdir()
    service = OHLCVCollectionService(
        folder / "data.sqlite", folder / "state.sqlite",
        provider=FakeProvider(candles),
        clock=lambda: datetime(2026, 12, 14, 1, 0, tzinfo=UTC).timestamp(),
    )
    service.historical_backfill("BTCUSDT", "1m", start_at=candles[0].timestamp, end_at=candles[-1].timestamp)
    del service
    shutil.rmtree(folder)
    assert not folder.exists()


def test_okx_swap_instrument_is_normalized_to_canonical_usdt_symbol(tmp_path):
    from dataclasses import replace
    base = _candles(4)
    okx_rows = [replace(c, symbol="BTC-USDT-SWAP", source="okx") for c in base]
    service = OHLCVCollectionService(
        tmp_path / "data.sqlite", tmp_path / "state.sqlite",
        provider=FakeProvider(okx_rows),
        clock=lambda: datetime(2026, 12, 14, 1, 0, tzinfo=UTC).timestamp(),
    )
    result = service.historical_backfill(
        "BTCUSDT", "1m", start_at=base[0].timestamp, end_at=base[-1].timestamp,
    )
    assert result["coverage"]["coverage_pct"] == 100
    stored = service.dataset.get_candles("BTCUSDT", "1m")
    assert len(stored) == 4
    assert {c.symbol for c in stored} == {"BTCUSDT"}
    assert {c.source for c in stored} == {"okx"}


def test_backfill_reports_completed_with_gaps_instead_of_false_completion(tmp_path):
    candles = _candles(10, missing=(3,))
    service = OHLCVCollectionService(
        tmp_path / "data.sqlite", tmp_path / "state.sqlite",
        provider=FakeProvider(candles),
        clock=lambda: datetime(2026, 12, 14, 1, 0, tzinfo=UTC).timestamp(),
    )
    result = service.historical_backfill(
        "BTCUSDT", "1m", start_at=candles[0].timestamp,
        end_at=datetime(2026, 12, 14, 0, 9, tzinfo=UTC),
    )
    assert result["status"] == "COMPLETED_WITH_GAPS"
    assert result["coverage"]["coverage_pct"] == 90
    assert result["gap_recovery"]["status"] == "GAPS_REMAIN"
    assert result["coverage"]["missing_candles"] == 1


def test_full_range_gap_recovery_repairs_historical_missing_bar(tmp_path):
    candles = _candles(8)
    service = OHLCVCollectionService(
        tmp_path / "data.sqlite", tmp_path / "state.sqlite",
        provider=FakeProvider(candles),
        clock=lambda: datetime(2026, 12, 14, 1, 0, tzinfo=UTC).timestamp(),
    )
    service.dataset.add_candles([c for c in candles if c.timestamp.minute != 3])
    start_ms = int(candles[0].timestamp.timestamp() * 1000)
    end_ms = int(candles[-1].timestamp.timestamp() * 1000)
    result = service.recover_range_gaps("BTCUSDT", "1m", start_ms=start_ms, end_ms=end_ms)
    assert result["candles_recovered"] == 1
    assert result["missing_unresolved"] == 0
    assert result["status"] == "HEALTHY"
