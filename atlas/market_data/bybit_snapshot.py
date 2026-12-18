"""Read-only assembly of a coherent Bybit linear-futures snapshot.

This service deliberately does not substitute spot data, invent risk tiers, or
perform order operations. It validates the assembled derivatives data before return.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from atlas.market_data.bybit import BybitMarketDataProvider
from atlas.market_data.snapshot import (
    FieldProvenance,
    FuturesSnapshot,
    FuturesSnapshotGate,
)


class BybitSnapshotAssembler:
    """Fetch and validate candles, mark/index, funding and open interest."""

    def __init__(self, provider: BybitMarketDataProvider | None = None) -> None:
        self.provider = provider or BybitMarketDataProvider(market_type="linear")
        if self.provider.market_type != "linear":
            raise ValueError("snapshot assembly requires Bybit linear futures")

    def fetch(self, symbol: str, timeframe: str, limit: int = 200) -> FuturesSnapshot:
        normalized = symbol.strip().upper().replace("/", "")
        candles = self.provider.fetch_ohlcv(normalized, timeframe, limit)
        mark = self.provider.fetch_mark_price(normalized)
        metrics = self.provider.fetch_current_derivatives_metrics(normalized)
        # Prefer the typed response which keeps provider observation time
        # separate from local receipt time. The legacy tuple API is supported
        # for test doubles/older providers but is never assigned an observed_at.
        risk_tier_fetch = getattr(self.provider, "fetch_risk_tier_snapshot", None)
        if callable(risk_tier_fetch):
            risk_tier_snapshot = risk_tier_fetch(normalized)
            risk_tiers = risk_tier_snapshot.tiers
            risk_tiers_observed_at = risk_tier_snapshot.observed_at
            risk_tiers_received_at = risk_tier_snapshot.received_at
            if risk_tier_snapshot.provider.strip().lower() != self.provider.name.strip().lower():
                raise ValueError("Bybit risk-tier provider provenance mismatch")
            if risk_tier_snapshot.symbol.strip().upper() != normalized:
                raise ValueError("Bybit risk-tier symbol mismatch")
        else:
            risk_tiers = self.provider.fetch_risk_tiers(normalized)
            risk_tiers_observed_at = None
            risk_tiers_received_at = datetime.now(UTC)
        if not risk_tiers:
            raise ValueError(
                "Bybit risk tiers unavailable; liquidation/risk assessment remains blocked"
            )

        if mark.get("symbol") != normalized or metrics.get("symbol") != normalized:
            raise ValueError("Bybit snapshot sources returned mismatched symbols")
        if mark.get("source") != self.provider.name or metrics.get("source") != self.provider.name:
            raise ValueError("Bybit snapshot provenance mismatch")

        mark_ts = datetime.fromisoformat(str(mark["timestamp"]))
        metrics_ts = datetime.fromisoformat(str(metrics["timestamp"]))
        if abs((mark_ts - metrics_ts).total_seconds()) > 10:
            raise ValueError("Bybit mark and derivatives metrics timestamps diverge")

        observed_at = min(mark_ts, metrics_ts)

        def field_lineage(field_key: str, response: dict) -> FieldProvenance:
            timestamp_kind = response.get("source_timestamp_kind")
            # Bybit's ticker "time" is a response-generation timestamp, not
            # the independent observation time of mark/index/funding/OI fields.
            raw_observed = response.get("field_observed_at")
            if raw_observed is None and timestamp_kind != "response_time":
                raw_observed = response.get("observed_at")
            observed_value = (
                datetime.fromisoformat(str(raw_observed))
                if raw_observed is not None
                else None
            )
            raw_available = response.get("available_at")
            if raw_available is None and timestamp_kind == "response_time":
                raw_available = response.get("observed_at") or response.get("timestamp")
            available_value = (
                datetime.fromisoformat(str(raw_available))
                if raw_available is not None
                else None
            )
            raw_received = response.get("received_at")
            received_value = (
                datetime.fromisoformat(str(raw_received))
                if raw_received is not None
                else None
            )
            return FieldProvenance(
                field_key=field_key,
                provider=str(response.get("source") or ""),
                source_event_id=(
                    str(response["source_event_id"])
                    if response.get("source_event_id")
                    else None
                ),
                observed_at=observed_value,
                # Response generation is the provider-side availability clock,
                # not a field observation clock.
                available_at=available_value,
                received_at=received_value,
                timestamp_precision=(
                    str(response["timestamp_precision"])
                    if response.get("timestamp_precision")
                    else None
                ),
                raw_payload_hash=(
                    str(response["raw_payload_hash"])
                    if response.get("raw_payload_hash")
                    else None
                ),
                source_timestamp_kind=(
                    str(response["source_timestamp_kind"])
                    if response.get("source_timestamp_kind")
                    else None
                ),
            )

        field_provenance = (
            field_lineage("mark_price", mark),
            field_lineage("index_price", mark),
            field_lineage("funding_rate", metrics),
            field_lineage("open_interest", metrics),
        )
        snapshot = FuturesSnapshot(
            provider=self.provider.name,
            symbol=normalized,
            contract_id=normalized,
            observed_at=observed_at,
            candles=tuple(candles),
            mark_price=Decimal(str(mark["mark_price"])),
            index_price=Decimal(str(mark["index_price"])),
            funding_rate=Decimal(str(metrics["funding_rate"])),
            open_interest=Decimal(str(metrics["open_interest"])),
            risk_tiers=tuple(risk_tiers),
            risk_tiers_observed_at=risk_tiers_observed_at,
            risk_tiers_received_at=risk_tiers_received_at,
            field_provenance=field_provenance,
        )
        interval_seconds = {
            "1m": 60,
            "3m": 180,
            "5m": 300,
            "15m": 900,
            "30m": 1800,
            "1h": 3600,
            "2h": 7200,
            "4h": 14400,
            "6h": 21600,
            "12h": 43200,
            "1d": 86400,
            "1w": 604800,
        }.get(timeframe)
        if interval_seconds is None:
            raise ValueError(f"Unsupported timeframe for snapshot: {timeframe}")
        FuturesSnapshotGate(
            max_snapshot_age_seconds=30,
            max_candle_age_seconds=max(120, interval_seconds * 2),
            max_risk_tier_age_seconds=900,
        ).validate(snapshot)
        return snapshot
