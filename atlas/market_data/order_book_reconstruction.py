"""In-memory reconstruction of a snapshot-anchored order book from normalized deltas."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from atlas.market_data.order_book_journal import OrderBookSequenceRecovery
from atlas.market_data.temporal_integrity import TemporalObservation, audit_temporal_observations


@dataclass(frozen=True, slots=True)
class BookReconstructionResult:
    state: str
    accepted: bool
    sequence: int | None
    best_bid: Decimal | None
    best_ask: Decimal | None
    reason: str


class OrderBookReconstructor:
    """Apply normalized [price, size] deltas only while sequence and time gates pass."""

    def __init__(self, *, source: str, instrument: str):
        if not source.strip() or not instrument.strip():
            raise ValueError("source and instrument are required")
        self.source = source
        self.instrument = instrument
        self.sequence = OrderBookSequenceRecovery()
        self._bids: dict[Decimal, Decimal] = {}
        self._asks: dict[Decimal, Decimal] = {}

    @staticmethod
    def _parse_levels(levels: Iterable[object], side: str, *, allow_zero: bool):
        parsed: dict[Decimal, Decimal] = {}
        for index, level in enumerate(levels):
            if not isinstance(level, (list, tuple)) or len(level) != 2:
                raise ValueError(f"{side}[{index}] must be a [price, size] pair")
            try:
                price = Decimal(str(level[0]))
                size = Decimal(str(level[1]))
            except (InvalidOperation, ValueError, TypeError) as exc:
                raise ValueError(f"{side}[{index}] contains invalid decimal values") from exc
            if not price.is_finite() or not size.is_finite() or price <= 0:
                raise ValueError(f"{side}[{index}] contains non-finite or non-positive price/size")
            if size < 0 or (not allow_zero and size == 0):
                raise ValueError(f"{side}[{index}] size is outside the permitted range")
            if price in parsed:
                raise ValueError(f"{side}[{index}] repeats a price level")
            parsed[price] = size
        return parsed

    def _result(self, accepted: bool, reason: str) -> BookReconstructionResult:
        return BookReconstructionResult(
            state=self.sequence.state,
            accepted=accepted,
            sequence=self.sequence.last_sequence,
            best_bid=max(self._bids, default=None),
            best_ask=min(self._asks, default=None),
            reason=reason,
        )

    def install_snapshot(
        self,
        *,
        bids: Iterable[object],
        asks: Iterable[object],
        sequence: int,
        observed_at: datetime,
        received_at: datetime,
        processed_at: datetime,
        timestamp_precision: str,
        source_clock: str,
        as_of: datetime,
        max_age_seconds: float,
    ) -> BookReconstructionResult:
        try:
            parsed_bids = self._parse_levels(bids, "bids", allow_zero=False)
            parsed_asks = self._parse_levels(asks, "asks", allow_zero=False)
            if not parsed_bids or not parsed_asks:
                raise ValueError("snapshot must contain bids and asks")
            best_bid, best_ask = max(parsed_bids), min(parsed_asks)
            if best_bid >= best_ask:
                raise ValueError("snapshot is crossed or locked")
            temporal = audit_temporal_observations(
                [
                    TemporalObservation(
                        source=self.source,
                        instrument=self.instrument,
                        channel="order_book_snapshot",
                        event_time=observed_at,
                        received_at=received_at,
                        processed_at=processed_at,
                        timestamp_precision=timestamp_precision,
                        source_timezone="UTC",
                        source_clock=source_clock,
                    )
                ],
                as_of=as_of,
                max_event_age_seconds=max_age_seconds,
            )
            if temporal.state != "PASS":
                raise ValueError("; ".join(temporal.errors))
            self.sequence.install_snapshot(sequence)
        except (ValueError, TypeError) as exc:
            self.sequence.reset()
            self._bids.clear()
            self._asks.clear()
            return self._result(False, str(exc))
        self._bids, self._asks = parsed_bids, parsed_asks
        return self._result(True, "snapshot installed")

    def apply_delta(
        self,
        *,
        previous_sequence: int,
        sequence: int,
        bids: Iterable[object],
        asks: Iterable[object],
        observed_at: datetime,
        received_at: datetime,
        processed_at: datetime,
        timestamp_precision: str,
        source_clock: str,
        as_of: datetime,
        max_age_seconds: float,
        max_future_skew_seconds: float = 5.0,
    ) -> BookReconstructionResult:
        chain = self.sequence.apply_update(
            previous_sequence=previous_sequence,
            sequence=sequence,
        )
        if not chain.accepted:
            return self._result(False, chain.reason)

        old_bids, old_asks = self._bids.copy(), self._asks.copy()
        try:
            bid_changes = self._parse_levels(bids, "bid_deltas", allow_zero=True)
            ask_changes = self._parse_levels(asks, "ask_deltas", allow_zero=True)
            for price, size in bid_changes.items():
                if size == 0:
                    self._bids.pop(price, None)
                else:
                    self._bids[price] = size
            for price, size in ask_changes.items():
                if size == 0:
                    self._asks.pop(price, None)
                else:
                    self._asks[price] = size
            if not self._bids or not self._asks:
                raise ValueError("delta emptied one side of the order book")
            best_bid, best_ask = max(self._bids), min(self._asks)
            if best_bid >= best_ask:
                raise ValueError("delta produced a crossed or locked order book")
            temporal = audit_temporal_observations(
                [
                    TemporalObservation(
                        source=self.source,
                        instrument=self.instrument,
                        channel="order_book_diff",
                        event_time=observed_at,
                        received_at=received_at,
                        processed_at=processed_at,
                        timestamp_precision=timestamp_precision,
                        source_timezone="UTC",
                        source_clock=source_clock,
                    )
                ],
                as_of=as_of,
                max_event_age_seconds=max_age_seconds,
                max_future_skew_seconds=max_future_skew_seconds,
            )
            if temporal.state != "PASS":
                raise ValueError("; ".join(temporal.errors))
        except (ValueError, TypeError) as exc:
            self._bids, self._asks = old_bids, old_asks
            self.sequence.state = "RESNAPSHOT_REQUIRED"
            return self._result(False, str(exc))
        return self._result(True, "delta applied")

    def apply_bybit_delta(
        self,
        *,
        update_id: int,
        bids: Iterable[object],
        asks: Iterable[object],
        observed_at: datetime,
        received_at: datetime,
        processed_at: datetime,
        timestamp_precision: str,
        source_clock: str,
        as_of: datetime,
        max_age_seconds: float,
        max_future_skew_seconds: float = 5.0,
    ) -> BookReconstructionResult:
        """Apply Bybit V5 delta using documented consecutive u update IDs.

        Bybit's seq is a cross-sequence, not a per-stream previous pointer;
        it is intentionally not used for continuity validation here.
        """
        if isinstance(update_id, bool) or not isinstance(update_id, int) or update_id < 0:
            self.sequence.state = "RESNAPSHOT_REQUIRED"
            return self._result(False, "Bybit update ID must be a non-negative integer")
        previous = self.sequence.last_sequence
        if self.sequence.state != "SYNCHRONIZED" or previous is None:
            return self._result(False, "no synchronized snapshot; fresh snapshot required")
        if update_id == 1:
            self.sequence.state = "RESNAPSHOT_REQUIRED"
            return self._result(False, "Bybit update ID reset (u=1); fresh snapshot required")
        if update_id <= previous:
            return self._result(False, "duplicate or stale Bybit update ignored")
        if update_id != previous + 1:
            self.sequence.state = "RESNAPSHOT_REQUIRED"
            self.sequence.gap_count += 1
            return self._result(
                False,
                f"Bybit update-ID gap: received={update_id}, expected={previous + 1}",
            )
        return self.apply_delta(
            previous_sequence=previous,
            sequence=update_id,
            bids=bids,
            asks=asks,
            observed_at=observed_at,
            received_at=received_at,
            processed_at=processed_at,
            timestamp_precision=timestamp_precision,
            source_clock=source_clock,
            as_of=as_of,
            max_age_seconds=max_age_seconds,
            max_future_skew_seconds=max_future_skew_seconds,
        )

    def snapshot(self) -> dict[str, tuple[tuple[Decimal, Decimal], ...]]:
        if self.sequence.state != "SYNCHRONIZED":
            raise RuntimeError("order book is not synchronized; snapshot cannot be consumed")
        return {
            "bids": tuple(sorted(self._bids.items(), reverse=True)),
            "asks": tuple(sorted(self._asks.items())),
        }
