from datetime import UTC, datetime, timedelta
from decimal import Decimal
import pytest
from atlas.market_data.base import OHLCV
from atlas.research.dataset_snapshot import build_dataset_snapshot, DatasetSnapshotRegistry


def candle(i=0, close="100", source="bitget"):
    price = Decimal(close)
    return OHLCV(datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=15*i), price, price+1, price-1, price, Decimal("10"), "BTCUSDT", "15m", source)


def test_snapshot_hash_is_order_independent_and_retrieval_time_independent():
    first = build_dataset_snapshot([candle(0), candle(1)], retrieved_at=datetime(2026, 1, 2, tzinfo=UTC))
    second = build_dataset_snapshot([candle(1), candle(0)], retrieved_at=datetime(2026, 1, 3, tzinfo=UTC))
    assert first["dataset_hash"] == second["dataset_hash"]
    assert first["dataset_id"] == second["dataset_id"]
    assert first["retrieved_at"] != second["retrieved_at"]


def test_snapshot_detects_gaps_and_content_mutation():
    snapshot = build_dataset_snapshot([candle(0), candle(2)])
    assert snapshot["gap_count"] == 1
    assert snapshot["gaps"][0]["missing_bars"] == 1
    assert snapshot["dataset_hash"] != build_dataset_snapshot([candle(0), candle(2, "101")])["dataset_hash"]


def test_snapshot_rejects_duplicate_timestamps_and_mixed_sources():
    with pytest.raises(ValueError, match="Duplicate"):
        build_dataset_snapshot([candle(0), candle(0)])
    with pytest.raises(ValueError, match="one source"):
        build_dataset_snapshot([candle(0), candle(1, source="okx")])


def test_snapshot_rejects_unaligned_and_invalid_ohlcv():
    bad_time = OHLCV(datetime(2026, 1, 1, 0, 1, tzinfo=UTC), Decimal("100"), Decimal("101"), Decimal("99"), Decimal("100"), Decimal("1"), "BTCUSDT", "15m", "bitget")
    with pytest.raises(ValueError, match="aligned"):
        build_dataset_snapshot([bad_time])
    bad_price = OHLCV(datetime(2026, 1, 1, tzinfo=UTC), Decimal("100"), Decimal("90"), Decimal("99"), Decimal("100"), Decimal("1"), "BTCUSDT", "15m", "bitget")
    with pytest.raises(ValueError, match="OHLC"):
        build_dataset_snapshot([bad_price])


def test_registry_is_idempotent_and_preserves_first_manifest(tmp_path):
    registry = DatasetSnapshotRegistry(tmp_path / "datasets.sqlite")
    first = build_dataset_snapshot([candle(0)], retrieved_at=datetime(2026, 1, 2, tzinfo=UTC))
    later = build_dataset_snapshot([candle(0)], retrieved_at=datetime(2026, 1, 3, tzinfo=UTC))
    a = registry.register(first)
    b = registry.register(later)
    assert a["manifest"]["retrieved_at"] == first["retrieved_at"]
    assert b["already_registered"] is True
    assert registry.get(first["dataset_hash"])["manifest"] == first


def test_registry_rejects_tampered_snapshot_content(tmp_path):
    registry = DatasetSnapshotRegistry(tmp_path / "datasets.sqlite")
    snapshot = build_dataset_snapshot([candle(0)])
    snapshot["content"]["candles"][0]["close"] = "999"
    with pytest.raises(ValueError, match="does not match"):
        registry.register(snapshot)


def test_ohlcv_store_snapshot_uses_persisted_rows(tmp_path):
    from atlas.research.ohlcv_store import OHLCVDatasetStore
    store = OHLCVDatasetStore(tmp_path / "ohlcv.sqlite")
    store.add_candles([candle(1), candle(0)])
    snapshot = store.snapshot("BTCUSDT", "15m", retrieved_at=datetime(2026, 1, 2, tzinfo=UTC))
    assert snapshot["count"] == 2
    assert snapshot["content"]["candles"][0]["timestamp"] == "2026-01-01T00:00:00.000000Z"


def test_registry_rejects_tampered_derived_metadata(tmp_path):
    registry = DatasetSnapshotRegistry(tmp_path / "datasets.sqlite")
    snapshot = build_dataset_snapshot([candle(0), candle(2)])
    snapshot["gap_count"] = 0
    with pytest.raises(ValueError, match="gap_count"):
        registry.register(snapshot)


def test_registry_rejects_tampered_dataset_identity(tmp_path):
    registry = DatasetSnapshotRegistry(tmp_path / "datasets.sqlite")
    snapshot = build_dataset_snapshot([candle(0)])
    snapshot["dataset_id"] = "forged"
    with pytest.raises(ValueError, match="dataset_id"):
        registry.register(snapshot)


def test_ingestion_can_register_snapshot_from_persisted_dataset(tmp_path):
    from atlas.research.ingest import ingest_bybit_linear
    from atlas.research.ohlcv_store import OHLCVDatasetStore

    class Provider:
        name = "bitget"
        def fetch_ohlcv(self, symbol, timeframe, limit=200):
            return [candle(0), candle(1)]

    store = OHLCVDatasetStore(tmp_path / "ohlcv.sqlite")
    registry = DatasetSnapshotRegistry(tmp_path / "snapshots.sqlite")
    result = ingest_bybit_linear("BTCUSDT", "15m", limit=2, store=store,
                                 provider=Provider(), snapshot_registry=registry)
    snapshot = result["dataset_snapshot"]
    assert snapshot["count"] == 2
    assert registry.get(snapshot["dataset_hash"])["manifest"]["dataset_hash"] == snapshot["dataset_hash"]


def test_experiment_registry_can_require_registered_dataset_snapshot(tmp_path):
    from atlas.research.experiment_integrity import ExperimentIdentity
    from atlas.research.experiment_registry import ExperimentRegistry
    registry_ds = DatasetSnapshotRegistry(tmp_path / "datasets.sqlite")
    registry_exp = ExperimentRegistry(tmp_path / "experiments.sqlite", dataset_registry=registry_ds)
    snap = build_dataset_snapshot([candle(0)])
    identity = ExperimentIdentity(model_version="m", strategy_version="s", dataset_id=snap["dataset_id"], dataset_hash=snap["dataset_hash"], feature_version="f", parameters={}, validation_method="wf", cost_model="costs")
    with pytest.raises(KeyError, match="not registered"):
        registry_exp.register(identity)
    registry_ds.register(snap)
    assert registry_exp.register(identity).status == "REGISTERED"


def test_experiment_registry_rejects_wrong_registered_dataset_id(tmp_path):
    from atlas.research.experiment_integrity import ExperimentIdentity
    from atlas.research.experiment_registry import ExperimentRegistry
    dsreg = DatasetSnapshotRegistry(tmp_path / "ds.sqlite")
    snapshot = build_dataset_snapshot([candle(0)])
    dsreg.register(snapshot)
    exreg = ExperimentRegistry(tmp_path / "ex.sqlite", dataset_registry=dsreg)
    identity = ExperimentIdentity(model_version="m", strategy_version="s", dataset_id="forged", dataset_hash=snapshot["dataset_hash"], feature_version="f", parameters={}, validation_method="wf", cost_model="costs")
    with pytest.raises(ValueError, match="dataset_id"):
        exreg.register(identity)
