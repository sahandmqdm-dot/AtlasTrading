import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.integrations.evidence_exporter import (
    EvidenceExportError,
    EvidenceProvenance,
    export_futures_snapshot,
)
from atlas.market_data.base import OHLCV
from atlas.market_data.snapshot import FieldProvenance, FuturesSnapshot


def _snapshot():
    now = datetime.now(UTC)
    candle = OHLCV(
        timestamp=now - timedelta(minutes=1),
        open=Decimal("100"), high=Decimal("105"), low=Decimal("99"),
        close=Decimal("103"), volume=Decimal("12"),
        symbol="BTCUSDT", timeframe="1m", source="bybit",
    )
    return FuturesSnapshot(
        provider="bybit", symbol="BTCUSDT", contract_id="BTCUSDT",
        observed_at=now - timedelta(seconds=2), candles=(candle,),
        mark_price=Decimal("103.1"), index_price=Decimal("103.0"),
        funding_rate=Decimal("0.0001"), open_interest=Decimal("5000"),
        open_interest_unit="BASE_ASSET",
        field_provenance=tuple(
            FieldProvenance(
                field_key=key, provider="bybit",
                source_event_id=f"bybit:linear:BTCUSDT:ticker:{key}",
                observed_at=now - timedelta(seconds=3),
                available_at=now - timedelta(seconds=2),
                received_at=now - timedelta(seconds=1),
                timestamp_precision="ms",
                raw_payload_hash=f"{index + 1:064x}",
                source_timestamp_kind="provider_event_time",
            )
            for index, key in enumerate(
                ("mark_price", "index_price", "funding_rate", "open_interest")
            )
        ),
    )


def _provenance(snapshot, now):
    keys = ("mark_price", "index_price", "funding_rate", "open_interest", "candles[0]")
    field_map = {item.field_key: item for item in snapshot.field_provenance}
    records = []
    for index, key in enumerate(keys):
        field_item = field_map.get(key)
        records.append(
            EvidenceProvenance(
                evidence_id=f"bybit-event-{index}", key=key, source="bybit",
                observed_at=(
                    field_item.observed_at if field_item else now - timedelta(seconds=3)
                ),
                available_at=(
                    field_item.available_at if field_item else now - timedelta(seconds=2)
                ),
                received_at=(
                    field_item.received_at if field_item else now - timedelta(seconds=1)
                ),
                timestamp_precision="ms",
                source_event_id=(
                    field_item.source_event_id if field_item else f"candle-event-{index}"
                ),
                source_event_id_kind="DERIVED_ROW_KEY",
                source_timestamp_kind=(
                    field_item.source_timestamp_kind if field_item else "source_row_timestamp"
                ),
                raw_payload_hash=(
                    field_item.raw_payload_hash if field_item else "c" * 64
                ),
                origin="LIVE_RESPONSE",
            )
        )
    return tuple(records)


def test_exporter_creates_deterministic_content_addressed_manifest():
    now = datetime.now(UTC)
    snapshot = _snapshot()
    kwargs = dict(
        timeframe="1m", as_of=now, provenance=_provenance(snapshot, now),
        engine_id="atlas", engine_version="6.0",
    )
    first = export_futures_snapshot(snapshot, **kwargs)
    second = export_futures_snapshot(snapshot, **kwargs)
    assert first.snapshot_id == first.content_hash
    assert first.snapshot_id == second.snapshot_id
    document = json.loads(first.canonical_json)
    assert document["schema_version"] == "atlas.evidence.v2"
    assert all(item["origin"] == "LIVE_RESPONSE" for item in document["evidence"])
    assert first.engine_id == "atlas"


def test_exporter_rejects_missing_open_interest_unit():
    from dataclasses import replace

    now = datetime.now(UTC)
    snapshot = replace(_snapshot(), open_interest_unit=None)
    with pytest.raises(EvidenceExportError, match="open_interest_unit"):
        export_futures_snapshot(
            snapshot, timeframe="1m", as_of=now,
            provenance=_provenance(snapshot, now),
            engine_id="atlas", engine_version="6.0",
        )


def test_exporter_rejects_unknown_origin_value():
    now = datetime.now(UTC)
    snapshot = _snapshot()
    records = list(_provenance(snapshot, now))
    records[0] = EvidenceProvenance(
        evidence_id=records[0].evidence_id, key=records[0].key,
        source=records[0].source, observed_at=records[0].observed_at,
        available_at=records[0].available_at, received_at=records[0].received_at,
        timestamp_precision="ms", source_event_id=records[0].source_event_id,
        raw_payload_hash=records[0].raw_payload_hash, origin="UNCLASSIFIED",
    )
    with pytest.raises(EvidenceExportError, match="origin is invalid"):
        export_futures_snapshot(
            snapshot, timeframe="1m", as_of=now, provenance=tuple(records),
            engine_id="atlas", engine_version="6.0",
        )


def test_exporter_fails_closed_when_source_native_ids_or_receive_times_missing():
    now = datetime.now(UTC)
    with pytest.raises(EvidenceExportError, match="missing source-native provenance"):
        export_futures_snapshot(
            _snapshot(), timeframe="1m", as_of=now, provenance=(),
            engine_id="atlas", engine_version="6.0",
        )


def test_exporter_rejects_unknown_timestamp_kind():
    from dataclasses import replace

    now = datetime.now(UTC)
    snapshot = _snapshot()
    records = list(_provenance(snapshot, now))
    records[0] = replace(records[0], source_timestamp_kind="UNKNOWN")
    with pytest.raises(EvidenceExportError, match="source timestamp kind is not PIT-certified"):
        export_futures_snapshot(
            snapshot, timeframe="1m", as_of=now, provenance=tuple(records),
            engine_id="atlas", engine_version="6.0",
        )


def test_exporter_rejects_ambiguous_source_timestamp_kind():
    now = datetime.now(UTC)
    snapshot = _snapshot()
    records = list(_provenance(snapshot, now))
    first = records[0]
    records[0] = EvidenceProvenance(
        evidence_id=first.evidence_id, key=first.key, source=first.source,
        observed_at=first.observed_at, available_at=first.available_at,
        received_at=first.received_at, timestamp_precision=first.timestamp_precision,
        source_event_id=first.source_event_id, source_event_id_kind=first.source_event_id_kind,
        source_timestamp_kind="response_time", raw_payload_hash=first.raw_payload_hash,
        origin=first.origin,
    )
    with pytest.raises(EvidenceExportError, match="source timestamp kind is not PIT-certified"):
        export_futures_snapshot(
            snapshot, timeframe="1m", as_of=now, provenance=tuple(records),
            engine_id="atlas", engine_version="6.0",
        )


def test_exporter_rejects_ambiguous_source_event_id_kind():
    now = datetime.now(UTC)
    snapshot = _snapshot()
    records = list(_provenance(snapshot, now))
    first = records[0]
    records[0] = EvidenceProvenance(
        evidence_id=first.evidence_id, key=first.key, source=first.source,
        observed_at=first.observed_at, available_at=first.available_at,
        received_at=first.received_at, timestamp_precision=first.timestamp_precision,
        source_event_id=first.source_event_id, source_event_id_kind="TIMESTAMP_GUESS",
        raw_payload_hash=first.raw_payload_hash, origin=first.origin,
    )
    with pytest.raises(EvidenceExportError, match="source event ID kind is invalid"):
        export_futures_snapshot(
            snapshot, timeframe="1m", as_of=now, provenance=tuple(records),
            engine_id="atlas", engine_version="6.0",
        )


def test_exporter_rejects_duplicate_evidence_ids():
    now = datetime.now(UTC)
    snapshot = _snapshot()
    records = list(_provenance(snapshot, now))
    records[1] = EvidenceProvenance(
        evidence_id=records[0].evidence_id, key=records[1].key,
        source=records[1].source, observed_at=records[1].observed_at,
        available_at=records[1].available_at, received_at=records[1].received_at,
        timestamp_precision="ms",
    )
    with pytest.raises(EvidenceExportError, match="duplicate or missing"):
        export_futures_snapshot(
            snapshot, timeframe="1m", as_of=now, provenance=tuple(records),
            engine_id="atlas", engine_version="6.0",
        )


def test_exporter_rejects_availability_after_cutoff():
    now = datetime.now(UTC)
    snapshot = _snapshot()
    records = list(_provenance(snapshot, now))
    records[0] = EvidenceProvenance(
        evidence_id=records[0].evidence_id, key=records[0].key,
        source=records[0].source, observed_at=now - timedelta(seconds=1),
        available_at=now + timedelta(seconds=1),
        received_at=now + timedelta(seconds=2), timestamp_precision="ms",
        source_event_id=records[0].source_event_id,
        source_event_id_kind=records[0].source_event_id_kind,
        source_timestamp_kind=records[0].source_timestamp_kind,
    )
    with pytest.raises(EvidenceExportError, match="cutoff"):
        export_futures_snapshot(
            snapshot, timeframe="1m", as_of=now, provenance=tuple(records),
            engine_id="atlas", engine_version="6.0",
        )


def test_exporter_rejects_availability_before_observation():
    now = datetime.now(UTC)
    snapshot = _snapshot()
    records = list(_provenance(snapshot, now))
    records[0] = EvidenceProvenance(
        evidence_id=records[0].evidence_id, key=records[0].key,
        source=records[0].source, observed_at=now - timedelta(seconds=1),
        available_at=now - timedelta(seconds=2),
        received_at=now - timedelta(seconds=1), timestamp_precision="ms",
        source_event_id=records[0].source_event_id,
        source_event_id_kind=records[0].source_event_id_kind,
        source_timestamp_kind=records[0].source_timestamp_kind,
    )
    with pytest.raises(EvidenceExportError, match="precedes"):
        export_futures_snapshot(
            snapshot, timeframe="1m", as_of=now, provenance=tuple(records),
            engine_id="atlas", engine_version="6.0",
        )


def test_exporter_rejects_risk_tiers_without_provider_observation_timestamp():
    from atlas.market_data.snapshot import FuturesRiskTier

    value = _snapshot()
    value = FuturesSnapshot(
        provider=value.provider, symbol=value.symbol, contract_id=value.contract_id,
        observed_at=value.observed_at, candles=value.candles,
        mark_price=value.mark_price, index_price=value.index_price,
        funding_rate=value.funding_rate, open_interest=value.open_interest,
        open_interest_unit=value.open_interest_unit,
        risk_tiers=(
            FuturesRiskTier(
                1, Decimal("0"), Decimal("100000"), Decimal("0.005"),
                Decimal("100"), "bybit",
            ),
        ),
        risk_tiers_observed_at=None,
        risk_tiers_received_at=datetime.now(UTC),
    )
    now = datetime.now(UTC)
    with pytest.raises(EvidenceExportError, match="PIT-ineligible"):
        export_futures_snapshot(
            value, timeframe="1m", as_of=now, provenance=_provenance(value, now),
            engine_id="atlas", engine_version="6.0",
        )


def test_exporter_rejects_receive_timestamp_after_cutoff():
    now = datetime.now(UTC)
    snapshot = _snapshot()
    records = list(_provenance(snapshot, now))
    records[0] = EvidenceProvenance(
        evidence_id=records[0].evidence_id, key=records[0].key,
        source=records[0].source, observed_at=now - timedelta(seconds=3),
        available_at=now - timedelta(seconds=2),
        received_at=now + timedelta(seconds=1), timestamp_precision="ms",
        source_event_id=records[0].source_event_id,
        source_event_id_kind=records[0].source_event_id_kind,
        source_timestamp_kind=records[0].source_timestamp_kind,
    )
    with pytest.raises(EvidenceExportError, match="cutoff"):
        export_futures_snapshot(
            snapshot, timeframe="1m", as_of=now, provenance=tuple(records),
            engine_id="atlas", engine_version="6.0",
        )


def test_exporter_rejects_receive_timestamp_before_availability():
    now = datetime.now(UTC)
    snapshot = _snapshot()
    records = list(_provenance(snapshot, now))
    records[0] = EvidenceProvenance(
        evidence_id=records[0].evidence_id, key=records[0].key,
        source=records[0].source, observed_at=now - timedelta(seconds=3),
        available_at=now - timedelta(seconds=2),
        received_at=now - timedelta(seconds=4), timestamp_precision="ms",
        source_event_id=records[0].source_event_id,
        source_event_id_kind=records[0].source_event_id_kind,
        source_timestamp_kind=records[0].source_timestamp_kind,
    )
    with pytest.raises(EvidenceExportError, match="received_at precedes"):
        export_futures_snapshot(
            snapshot, timeframe="1m", as_of=now, provenance=tuple(records),
            engine_id="atlas", engine_version="6.0",
        )



def test_exporter_rejects_core_field_without_snapshot_provenance():
    now = datetime.now(UTC)
    snapshot = _snapshot()
    from dataclasses import replace

    invalid = replace(snapshot, field_provenance=())
    with pytest.raises(EvidenceExportError, match="per-field snapshot provenance"):
        export_futures_snapshot(
            invalid, timeframe="1m", as_of=now,
            provenance=_provenance(invalid, now),
            engine_id="atlas", engine_version="6.0",
        )


def test_exporter_rejects_evidence_hash_not_bound_to_snapshot_field():
    now = datetime.now(UTC)
    snapshot = _snapshot()
    records = list(_provenance(snapshot, now))
    first = records[0]
    records[0] = EvidenceProvenance(
        evidence_id=first.evidence_id, key=first.key, source=first.source,
        observed_at=first.observed_at, available_at=first.available_at,
        received_at=first.received_at, timestamp_precision=first.timestamp_precision,
        source_event_id=first.source_event_id, source_timestamp_kind=first.source_timestamp_kind,
        raw_payload_hash="f" * 64,
    )
    with pytest.raises(EvidenceExportError, match="raw payload hash differs"):
        export_futures_snapshot(
            snapshot, timeframe="1m", as_of=now, provenance=tuple(records),
            engine_id="atlas", engine_version="6.0",
        )
