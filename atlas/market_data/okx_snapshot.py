"""PIT-eligible OKX linear-futures snapshot assembly for APEX export.

Only source-timestamped market observations enter PIT evidence. Unversioned
position tiers travel in a separately hashed LOCAL_CONFIG_OBSERVATION envelope;
they are never promoted into historical evidence or replay.
"""
from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from atlas.integrations.evidence_exporter import (
    EvidenceExport,
    EvidenceProvenance,
    export_futures_snapshot,
)
from atlas.market_data.okx import OKXMarketDataError, OKXMarketDataProvider
from atlas.market_data.snapshot import FieldProvenance, FuturesSnapshot, FuturesSnapshotGate

_INTERVAL_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "2h": 7200, "4h": 14400, "6h": 21600, "12h": 43200,
    "1d": 86400, "1w": 604800,
}


class OKXSnapshotAssemblyError(ValueError):
    """OKX data cannot be assembled into a coherent PIT research snapshot."""


# Open interest REST observations can lag faster price/funding endpoints.
# Use an explicit per-field freshness budget; never substitute receipt time.
_FIELD_MAX_AGE_SECONDS = {
    "mark": 90.0,
    "index": 90.0,
    "funding": 90.0,
    "interest": 360.0,
}


def _hash_payload(payload: dict[str, Any]) -> str:
    raw = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _decimal(value: Any, label: str, *, positive: bool = False) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise OKXSnapshotAssemblyError(f"{label} is not a valid Decimal") from exc
    if not result.is_finite() or (positive and result <= 0):
        raise OKXSnapshotAssemblyError(f"{label} is non-finite or outside its allowed range")
    return result


def _time_ms(value: Any, label: str) -> datetime:
    try:
        timestamp = int(value)
        if timestamp <= 0:
            raise ValueError("timestamp must be positive")
        return datetime.fromtimestamp(timestamp / 1000, tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        raise OKXSnapshotAssemblyError(f"{label} timestamp is invalid") from exc


class OKXSnapshotAssembler:
    """Assemble one coherent OKX snapshot without fabricating provider clocks."""

    def __init__(self, provider: OKXMarketDataProvider | None = None) -> None:
        # Six public endpoints are fetched concurrently; allow transient OKX latency
        # while staying well inside APEX's 90-second upstream request budget.
        self.provider = provider or OKXMarketDataProvider(timeout_seconds=15.0)

    def _fetch_json_with_receipt(
        self, path: str, params: dict[str, str]
    ) -> tuple[dict[str, Any], datetime]:
        """Return a decoded provider payload with its local first-available clock."""
        payload = self.provider._get_json(path, params)
        received_at = getattr(payload, "received_at", None)
        if not isinstance(received_at, datetime):
            received_at = datetime.now(UTC)
        return payload, received_at

    def fetch_bulk_context(self) -> dict[str, Any]:
        """Fetch current mark, index and OI rows for the full linear-swap universe."""
        requests = (
            ("mark", "/api/v5/public/mark-price", {"instType": "SWAP"}),
            ("index", "/api/v5/market/index-tickers", {"quoteCcy": "USDT"}),
            ("interest", "/api/v5/public/open-interest", {"instType": "SWAP"}),
        )
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="okx-apex-bulk") as pool:
            futures = {
                name: pool.submit(self._fetch_json_with_receipt, path, params)
                for name, path, params in requests
            }
            responses = {name: future.result() for name, future in futures.items()}

        rows_by_field: dict[str, dict[str, dict[str, Any]]] = {}
        received_at: dict[str, datetime] = {}
        response_hashes: dict[str, str] = {}
        for name, (payload, received) in responses.items():
            data = payload.get("data")
            if not isinstance(data, list) or not data:
                raise OKXSnapshotAssemblyError(f"OKX bulk {name} response is empty")
            indexed: dict[str, dict[str, Any]] = {}
            for row in data:
                if not isinstance(row, dict):
                    raise OKXSnapshotAssemblyError(f"OKX bulk {name} row is invalid")
                instrument_id = row.get("instId")
                if not isinstance(instrument_id, str) or not instrument_id:
                    raise OKXSnapshotAssemblyError(f"OKX bulk {name} row has no instId")
                if instrument_id in indexed:
                    raise OKXSnapshotAssemblyError(
                        f"OKX bulk {name} response contains duplicate {instrument_id}"
                    )
                indexed[instrument_id] = row
            rows_by_field[name] = indexed
            received_at[name] = received
            response_hashes[name] = _hash_payload(payload)
        return {
            "schema": "atlas.okx-bulk-market-context.v1",
            "rows": rows_by_field,
            "received_at": received_at,
            "response_hashes": response_hashes,
        }

    def fetch(
        self, symbol: str, timeframe: str, limit: int = 200, *,
        include_operational_metadata: bool = True,
        bulk_context: dict[str, Any] | None = None,
    ) -> EvidenceExport:
        interval_seconds = _INTERVAL_SECONDS.get(timeframe)
        if interval_seconds is None:
            raise ValueError(f"Unsupported OKX snapshot timeframe: {timeframe}")
        if not 30 <= limit <= 1000:
            raise ValueError("snapshot limit must be between 30 and 1000")

        instrument_id = self.provider._instrument_id(symbol)
        index_id = instrument_id.removesuffix("-SWAP")

        requests = [
            ("funding", "/api/v5/public/funding-rate", {"instId": instrument_id}),
        ]
        if bulk_context is None:
            requests.extend((
                ("mark", "/api/v5/public/mark-price", {
                    "instType": "SWAP", "instId": instrument_id,
                }),
                ("index", "/api/v5/market/index-tickers", {"instId": index_id}),
                ("interest", "/api/v5/public/open-interest", {
                    "instType": "SWAP", "instId": instrument_id,
                }),
            ))
        tier_fetch = (
            getattr(self.provider, "fetch_position_tier_observation", None)
            if include_operational_metadata else None
        )
        contract_fetch = (
            getattr(self.provider, "fetch_contract_spec_observation", None)
            if include_operational_metadata else None
        )
        with ThreadPoolExecutor(max_workers=5, thread_name_prefix="okx-apex-snapshot") as pool:
            candle_future = pool.submit(
                self.provider.fetch_ohlcv, instrument_id, timeframe, limit
            )
            futures = {
                name: pool.submit(self._fetch_json_with_receipt, path, params)
                for name, path, params in requests
            }
            tier_future = (
                pool.submit(tier_fetch, instrument_id, td_mode="isolated")
                if callable(tier_fetch) else None
            )
            contract_future = (
                pool.submit(contract_fetch, instrument_id)
                if callable(contract_fetch) else None
            )
            candles = candle_future.result()
            responses = {name: future.result() for name, future in futures.items()}
            payloads = {name: response[0] for name, response in responses.items()}
            payload_received_at = {name: response[1] for name, response in responses.items()}
            if bulk_context is not None:
                if bulk_context.get("schema") != "atlas.okx-bulk-market-context.v1":
                    raise OKXSnapshotAssemblyError("OKX bulk context schema is invalid")
                rows = bulk_context.get("rows")
                received = bulk_context.get("received_at")
                if not isinstance(rows, dict) or not isinstance(received, dict):
                    raise OKXSnapshotAssemblyError("OKX bulk context is incomplete")
                for name, expected_id in (
                    ("mark", instrument_id), ("index", index_id), ("interest", instrument_id)
                ):
                    field_rows = rows.get(name)
                    row = field_rows.get(expected_id) if isinstance(field_rows, dict) else None
                    observed_at = received.get(name)
                    if not isinstance(row, dict) or row.get("instId") != expected_id:
                        raise OKXSnapshotAssemblyError(
                            f"OKX bulk {name} row is missing or has mismatched instrument identity"
                        )
                    if not isinstance(observed_at, datetime):
                        raise OKXSnapshotAssemblyError(
                            f"OKX bulk {name} receipt timestamp is invalid"
                        )
                    payloads[name] = {"code": "0", "data": [row]}
                    payload_received_at[name] = observed_at
            try:
                risk_tier_observation = tier_future.result() if tier_future is not None else None
            except (OKXMarketDataError, ValueError):
                # Market research remains available, but risk evidence stays absent.
                risk_tier_observation = None
            try:
                contract_spec_observation = (
                    contract_future.result() if contract_future is not None else None
                )
            except (OKXMarketDataError, ValueError):
                contract_spec_observation = None
        if len(candles) < 30:
            raise OKXSnapshotAssemblyError("At least 30 confirmed candles are required")

        rows: dict[str, dict[str, Any]] = {}
        for name, payload in payloads.items():
            data = payload.get("data")
            if not isinstance(data, list) or not data or not isinstance(data[0], dict):
                raise OKXSnapshotAssemblyError(f"OKX {name} response has no valid data row")
            rows[name] = data[0]

        try:
            mark_row = rows["mark"]
            index_row = rows["index"]
            funding_row = rows["funding"]
            interest_row = rows["interest"]
            mark_price = _decimal(mark_row["markPx"], "mark_price", positive=True)
            index_price = _decimal(index_row["idxPx"], "index_price", positive=True)
            # The current endpoint returns the live predicted rate for the
            # upcoming settlement. Historical fundingTime is a settlement clock,
            # not the observation timestamp for a current PIT sample.
            funding_rate = _decimal(funding_row["fundingRate"], "funding_rate")
            # OKX `oiCcy` is base-coin quantity; `oi` is contract count.
            # Never substitute a contract count into the canonical base-asset field.
            oi_ccy = interest_row.get("oiCcy")
            if oi_ccy in (None, ""):
                raise OKXSnapshotAssemblyError(
                    "OKX base-asset open interest is unavailable; refusing contract-count fallback"
                )
            open_interest = _decimal(oi_ccy, "open_interest")
            if open_interest < 0:
                raise ValueError("open interest cannot be negative")
            mark_observed = _time_ms(mark_row["ts"], "mark_price")
            index_observed = _time_ms(index_row["ts"], "index_price")
            funding_observed = _time_ms(funding_row["ts"], "funding_rate")
            interest_observed = _time_ms(interest_row["ts"], "open_interest")
        except (KeyError, TypeError, ValueError) as exc:
            raise OKXSnapshotAssemblyError(
                f"OKX derivatives observation is invalid: {exc}"
            ) from exc

        # Each endpoint has its own update cadence. Do not compare mark/index
        # clocks to each other; require each source clock to be independently fresh.
        for endpoint_name, observed_at in (
            ("mark", mark_observed),
            ("index", index_observed),
            ("funding", funding_observed),
            ("interest", interest_observed),
        ):
            age_seconds = (payload_received_at[endpoint_name] - observed_at).total_seconds()
            max_age_seconds = _FIELD_MAX_AGE_SECONDS[endpoint_name]
            # A provider event timestamp ahead of local receipt cannot be assigned
            # a truthful available_at/received_at clock. Reject even sub-second
            # future skew instead of manufacturing a later receipt timestamp.
            if age_seconds < 0 or age_seconds > max_age_seconds:
                raise OKXSnapshotAssemblyError(
                    f"OKX {endpoint_name} observation is stale or future-dated: "
                    f"age={age_seconds:.1f}s max_age={max_age_seconds:.0f}s"
                )

        # OKX `ts` fields describe provider-side data-return/update clocks.
        # Funding `fundingTime` / `nextFundingTime` are settlement clocks and
        # must never be substituted for the current funding-rate observation time.
        # Availability is conservatively bounded by local response receipt.
        # Candle timestamps identify source-row open times and are handled below.
        field_values = (
            ("mark_price", mark_observed, "mark", "provider_event_time"),
            ("index_price", index_observed, "index", "provider_event_time"),
            ("funding_rate", funding_observed, "funding", "provider_event_time"),
            ("open_interest", interest_observed, "interest", "provider_event_time"),
        )
        field_provenance: list[FieldProvenance] = []
        provenance: list[EvidenceProvenance] = []
        for field_key, observed_at, endpoint_name, timestamp_kind in field_values:
            source_event_id = (
                f"okx:SWAP:{instrument_id}:{endpoint_name}:{int(observed_at.timestamp() * 1000)}"
            )
            raw_hash = _hash_payload(payloads[endpoint_name])
            field_received_at = payload_received_at[endpoint_name]
            field_provenance.append(FieldProvenance(
                field_key=field_key,
                provider="okx",
                source_event_id=source_event_id,
                observed_at=observed_at,
                available_at=field_received_at,
                received_at=field_received_at,
                timestamp_precision="ms",
                raw_payload_hash=raw_hash,
                source_timestamp_kind=timestamp_kind,
            ))
            provenance.append(EvidenceProvenance(
                evidence_id=source_event_id,
                key=field_key,
                source="okx",
                observed_at=observed_at,
                available_at=field_received_at,
                received_at=field_received_at,
                timestamp_precision="ms",
                source_event_id=source_event_id,
                source_timestamp_kind=timestamp_kind,
                raw_payload_hash=raw_hash,
                origin="LIVE_RESPONSE",
            ))

        snapshot = FuturesSnapshot(
            provider="okx",
            symbol=instrument_id,
            contract_id=instrument_id,
            observed_at=mark_observed,
            candles=tuple(candles),
            mark_price=mark_price,
            index_price=index_price,
            funding_rate=funding_rate,
            open_interest=open_interest,
            open_interest_unit="BASE_ASSET",
            risk_tiers=(),
            field_provenance=tuple(field_provenance),
        )
        FuturesSnapshotGate(
            max_snapshot_age_seconds=90,
            max_candle_age_seconds=max(120, interval_seconds * 2),
        ).validate(snapshot)

        for index, candle in enumerate(snapshot.candles):
            if (
                candle.received_at is None
                or candle.timestamp_precision != "ms"
                or not candle.source_event_id
                or not candle.raw_payload_hash
            ):
                raise OKXSnapshotAssemblyError(
                    f"candles[{index}] is missing source/receipt provenance"
                )
            observed_at = candle.timestamp + timedelta(seconds=interval_seconds)
            if candle.received_at < observed_at:
                raise OKXSnapshotAssemblyError(
                    f"candles[{index}] was received before its interval closed"
                )
            provenance.append(EvidenceProvenance(
                evidence_id=candle.source_event_id,
                key=f"candles[{index}]",
                source="okx",
                observed_at=observed_at,
                available_at=candle.received_at,
                received_at=candle.received_at,
                timestamp_precision="ms",
                source_event_id=candle.source_event_id,
                source_timestamp_kind="source_row_timestamp",
                raw_payload_hash=candle.raw_payload_hash,
                origin="LIVE_RESPONSE",
            ))

        as_of = datetime.now(UTC)
        return export_futures_snapshot(
            snapshot,
            timeframe=timeframe,
            as_of=as_of,
            provenance=tuple(provenance),
            engine_id="atlas",
            engine_version="atlas-okx-pit-snapshot/1.1",
            risk_tier_observation=risk_tier_observation,
            contract_spec_observation=contract_spec_observation,
        )
