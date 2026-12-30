from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV
from atlas.research.ohlcv_store import DatasetConflictError, OHLCVDatasetStore


def bar(i=0, close="10", source="bybit"):
    t = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=i * 15)
    c = Decimal(close)
    return OHLCV(
        t, c, c + Decimal("1"), c - Decimal("1"), c, Decimal("100"), "BTCUSDT", "15m", source
    )


def test_store_idempotent_and_ordered(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "dataset.sqlite")
    assert store.add_candles([bar(2), bar(0), bar(1)]) == 3
    assert store.add_candles([bar(0), bar(1)]) == 0
    data = store.get_candles("btcusdt", "15m")
    assert [x.timestamp for x in data] == sorted(x.timestamp for x in data)
    assert store.manifest("BTCUSDT", "15m")["count"] == 3
    assert len(store.get_candles("BTCUSDT", "15m", limit=2)) == 2


def test_conflicting_duplicate_rejected(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "data.db")
    store.add_candles([bar(0)])
    with pytest.raises(DatasetConflictError):
        store.add_candles([bar(0, "11")])
    with pytest.raises(DatasetConflictError):
        store.add_candles([bar(1), bar(1, "11")])


def test_invalid_ohlcv_rejected(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "data.db")
    b = bar(0)
    bad = OHLCV(
        b.timestamp, b.open, b.low, b.high, b.close, b.volume, b.symbol, b.timeframe, b.source
    )
    with pytest.raises(ValueError, match="Inconsistent"):
        store.add_candles([bad])


def test_limit_validation(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "data.db")
    for value in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            store.get_candles("BTCUSDT", "15m", limit=value)


def test_store_roundtrips_explicit_unit_provenance(tmp_path):
    from dataclasses import replace

    from atlas.research.ohlcv_store import OHLCVDatasetStore

    candle = replace(
        bar(),
        quote_unit="IRR",
        source_price_unit="TOMAN",
        volume_unit="BASE_ASSET",
        normalization="TOMAN_TO_IRR_X10",
    )
    store = OHLCVDatasetStore(tmp_path / "unit-provenance.sqlite3")
    assert store.add_candles([candle]) == 1
    restored = store.get_candles(candle.symbol, candle.timeframe)[0]
    assert restored.quote_unit == "IRR"
    assert restored.source_price_unit == "TOMAN"
    assert restored.normalization == "TOMAN_TO_IRR_X10"
    assert restored.volume_unit == "BASE_ASSET"


def test_legacy_store_rows_are_marked_unit_unknown(tmp_path):
    import sqlite3

    db_path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(db_path) as db:
        db.execute("""CREATE TABLE candles(
            symbol TEXT NOT NULL, timeframe TEXT NOT NULL, timestamp TEXT NOT NULL,
            open TEXT NOT NULL, high TEXT NOT NULL, low TEXT NOT NULL, close TEXT NOT NULL,
            volume TEXT NOT NULL, source TEXT NOT NULL,
            PRIMARY KEY(symbol,timeframe,timestamp))""")
        db.execute(
            "INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)",
            (
                "BTCIRT",
                "1h",
                "2026-01-01T00:00:00+00:00",
                "100",
                "110",
                "90",
                "105",
                "1",
                "nobitex",
            ),
        )

    store = OHLCVDatasetStore(db_path)
    restored = store.get_candles("BTCIRT", "1h")[0]
    assert restored.quote_unit == "UNKNOWN"
    assert restored.source_price_unit == "UNKNOWN"
    assert restored.normalization == "LEGACY_UNVERIFIED"


def test_store_preserves_raw_candle_provenance_but_not_pit_eligibility(tmp_path):
    from dataclasses import replace

    candle = replace(
        bar(),
        source_event_id="bybit:candle:BTCUSDT:1767225600000",
        received_at=datetime(2026, 1, 1, 0, 15, tzinfo=UTC),
        timestamp_precision="ms",
        raw_payload_hash="a" * 64,
    )
    store = OHLCVDatasetStore(tmp_path / "provenance.sqlite3")
    store.add_candles([candle])
    evidence = store.get_candle_evidence("BTCUSDT", "15m")[0]
    assert evidence["source_event_id"] == candle.source_event_id
    assert evidence["origin"] == candle.source
    assert evidence["received_at"] == candle.received_at.isoformat()
    assert evidence["observed_at"] is None
    assert evidence["timestamp_precision"] == "ms"
    assert evidence["raw_payload_hash"] == "a" * 64
    assert evidence["available_at"] is None
    assert evidence["source_timestamp_kind"] is None
    assert evidence["evidence_status"] == "INELIGIBLE"


def test_explicit_candle_evidence_requires_complete_chronology(tmp_path):
    from dataclasses import replace

    candle = replace(
        bar(),
        source_event_id="bybit:candle:BTCUSDT:1767225600000",
        observed_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        received_at=datetime(2026, 1, 1, 0, 20, tzinfo=UTC),
        timestamp_precision="ms",
        raw_payload_hash="b" * 64,
    )
    store = OHLCVDatasetStore(tmp_path / "explicit-evidence.sqlite3")
    store.add_candles([candle])
    available = datetime(2026, 1, 1, 0, 16, tzinfo=UTC)
    store.record_candle_evidence(
        candle.symbol,
        candle.timeframe,
        candle.timestamp,
        available_at=available,
        source_timestamp_kind="exchange_event_time",
        source_event_id_kind="DERIVED_ROW_KEY",
    )
    evidence = store.get_candle_evidence(candle.symbol, candle.timeframe, candle.timestamp)[0]
    assert evidence["available_at"] == available.isoformat()
    assert evidence["source_timestamp_kind"] == "exchange_event_time"
    assert evidence["evidence_status"] == "RECORDED"
    with pytest.raises(ValueError, match="precedes available_at"):
        store.record_candle_evidence(
            candle.symbol,
            candle.timeframe,
            candle.timestamp,
            available_at=datetime(2026, 1, 1, 0, 21, tzinfo=UTC),
            source_timestamp_kind="source_row_timestamp",
            source_event_id_kind="DERIVED_ROW_KEY",
        )


def test_explicit_candle_evidence_fails_closed_when_provenance_missing(tmp_path):
    store = OHLCVDatasetStore(tmp_path / "missing-evidence.sqlite3")
    candle = bar()
    store.add_candles([candle])
    with pytest.raises(ValueError, match="lacks required source provenance"):
        store.record_candle_evidence(
            candle.symbol,
            candle.timeframe,
            candle.timestamp,
            available_at=datetime(2026, 1, 1, 0, 1, tzinfo=UTC),
            source_timestamp_kind="source_row_timestamp",
            source_event_id_kind="DERIVED_ROW_KEY",
        )


def test_naive_receipt_timestamp_is_rejected(tmp_path):
    from dataclasses import replace

    store = OHLCVDatasetStore(tmp_path / "naive-receipt.sqlite3")
    with pytest.raises(ValueError, match="received_at must be timezone-aware"):
        store.add_candles([replace(bar(), received_at=datetime(2026, 1, 1))])

def test_store_persists_append_only_temporal_provenance(tmp_path):
    candle = OHLCV(
        datetime(2026, 1, 1, tzinfo=UTC),
        Decimal("10"), Decimal("11"), Decimal("9"), Decimal("10"),
        Decimal("100"), "BTCUSDT", "1m", "okx",
        source_event_id="okx:BTCUSDT:1m:1767225600000",
        received_at=datetime(2026, 1, 1, 0, 1, tzinfo=UTC),
        processed_at=datetime(2026, 1, 1, 0, 1, 1, tzinfo=UTC),
        timestamp_precision="ms",
        timestamp_semantics="CANDLE_OPEN_TIME",
        source_clock="OKX_CANDLE_OPEN_TIME",
        raw_payload_hash="abc123",
    )
    store = OHLCVDatasetStore(tmp_path / "temporal.sqlite")
    assert store.add_candles([candle]) == 1
    assert store.add_candles([candle]) == 0
    observations = store.get_observations("BTCUSDT", "1m")
    assert len(observations) == 1
    assert observations[0]["received_at"] == "2026-01-01T00:01:00+00:00"
    assert observations[0]["processed_at"] == "2026-01-01T00:01:01+00:00"
    assert observations[0]["timestamp_semantics"] == "CANDLE_OPEN_TIME"
    assert observations[0]["source_clock"] == "OKX_CANDLE_OPEN_TIME"
    assert observations[0]["raw_payload_hash"] == "abc123"
