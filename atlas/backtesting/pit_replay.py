"""Fail-closed point-in-time replay over provenance-preserving candle storage."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from atlas.backtesting.agent_replay import AgentReplayReport, run_agent_replay
from atlas.backtesting.engine import BacktestResult, run_backtest
from atlas.research.ohlcv_store import OHLCVDatasetStore


class PITReplayError(ValueError):
    """Raised when historical evidence cannot establish point-in-time validity."""


@dataclass(frozen=True, slots=True)
class PITReplayAudit:
    gate_passed: bool
    as_of: str
    candle_count: int
    evidence_count: int
    mode: str
    certification_status: str = "NOT_CERTIFIED_PROVIDER_COVERAGE_AND_INDEPENDENT_AUDIT_PENDING"
    scope: str = "PIT evidence gate passed; not cryptographically sealed or execution-authorized"


@dataclass(frozen=True, slots=True)
class PITReplayResult:
    audit: PITReplayAudit
    result: BacktestResult | AgentReplayReport


class PITReplayGate:
    """Validate one immutable evidence record for every candle before replay."""

    ALLOWED_PRECISIONS = {"s", "ms", "us", "ns"}
    ALLOWED_TIMESTAMP_KINDS = {"source_row_timestamp", "provider_event_time"}
    ALLOWED_EVENT_ID_KINDS = {"NATIVE_EVENT_ID", "DERIVED_ROW_KEY"}

    @staticmethod
    def _time(value: str | None, field: str) -> datetime:
        if not isinstance(value, str) or not value:
            raise PITReplayError(f"Missing {field}")
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise PITReplayError(f"Invalid {field}") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise PITReplayError(f"Naive {field}")
        return parsed.astimezone(UTC)

    @staticmethod
    def _payload_matches_candle(payload: bytes, endpoint: str, candle) -> bool:
        """Bind normalized OHLCV values to a row inside the retained raw response."""
        try:
            document = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return False
        if endpoint.startswith("/api/v5/market/"):
            rows = document.get("data") if isinstance(document, dict) else None
            if not isinstance(rows, list):
                return False
            expected_ms = int(candle.timestamp.astimezone(UTC).timestamp() * 1000)
            for row in rows:
                if not isinstance(row, list) or len(row) < 7:
                    continue
                try:
                    if int(row[0]) != expected_ms:
                        continue
                    actual = tuple(
                        Decimal(str(value)) for value in (row[1], row[2], row[3], row[4], row[6])
                    )
                    expected = (candle.open, candle.high, candle.low, candle.close, candle.volume)
                    return actual == expected
                except (ValueError, TypeError, InvalidOperation):
                    continue
            return False
        if endpoint == "/test/candles":
            if not isinstance(document, dict):
                return False
            try:
                if document.get("timestamp") != candle.timestamp.isoformat():
                    return False
                actual = tuple(
                    Decimal(str(document[key]))
                    for key in ("open", "high", "low", "close", "volume")
                )
                expected = (candle.open, candle.high, candle.low, candle.close, candle.volume)
                return actual == expected
            except (KeyError, ValueError, TypeError, InvalidOperation):
                return False
        return False

    def validate(self, candles, evidence, *, as_of: datetime, store=None) -> PITReplayAudit:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise PITReplayError("as_of must be timezone-aware")
        cutoff = as_of.astimezone(UTC)
        if not candles:
            raise PITReplayError("No candles supplied")
        by_timestamp = {}
        for item in evidence:
            key = item.get("timestamp")
            if key in by_timestamp:
                raise PITReplayError("Duplicate candle evidence timestamp")
            by_timestamp[key] = item
        if len(by_timestamp) != len(candles):
            raise PITReplayError("Candle/evidence count mismatch")

        for candle in candles:
            observed = candle.timestamp.astimezone(UTC)
            key = observed.isoformat()
            item = by_timestamp.get(key)
            if item is None:
                raise PITReplayError(f"Missing evidence for candle {key}")
            if item.get("evidence_status") != "RECORDED":
                raise PITReplayError(f"Evidence is not recorded for candle {key}")
            if (
                not isinstance(item.get("source_event_id"), str)
                or not item["source_event_id"].strip()
            ):
                raise PITReplayError("Missing source event identity")
            if item.get("source_event_id_kind") not in self.ALLOWED_EVENT_ID_KINDS:
                raise PITReplayError("Uncertified source event identity kind")
            if item.get("source_timestamp_kind") not in self.ALLOWED_TIMESTAMP_KINDS:
                raise PITReplayError("Uncertified source timestamp kind")
            if item.get("timestamp_precision") not in self.ALLOWED_PRECISIONS:
                raise PITReplayError("Unsupported timestamp precision")
            if item.get("origin") != candle.source:
                raise PITReplayError("Evidence origin does not match candle source")
            raw_hash = item.get("raw_payload_hash")
            if not isinstance(raw_hash, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", raw_hash):
                raise PITReplayError("Invalid raw payload SHA-256")
            recorded_observed = self._time(item.get("observed_at"), "observed_at")
            available = self._time(item.get("available_at"), "available_at")
            received = self._time(item.get("received_at"), "received_at")
            if recorded_observed != observed:
                raise PITReplayError("Observed timestamp does not match candle")
            if available < recorded_observed or received < available:
                raise PITReplayError("Invalid observed/available/received chronology")
            if not item.get("source_endpoint"):
                raise PITReplayError("Missing source endpoint")
            if store is None:
                raise PITReplayError("Payload archive store is required")
            archive_record = store.get_raw_payload_record(raw_hash)
            if archive_record is None:
                raise PITReplayError("Raw payload bytes are not archived")
            raw_payload = archive_record["payload"]
            if hashlib.sha256(raw_payload).hexdigest() != raw_hash.lower():
                raise PITReplayError("Archived raw payload hash mismatch")
            if archive_record["provider"] != item["origin"]:
                raise PITReplayError("Raw payload provider does not match candle origin")
            if archive_record["endpoint"] != item["source_endpoint"]:
                raise PITReplayError("Raw payload endpoint does not match evidence")
            archived_received = self._time(archive_record["received_at"], "archive received_at")
            if archived_received > received:
                raise PITReplayError("Archive receipt is later than candle receipt")
            if archive_record["byte_length"] != len(raw_payload):
                raise PITReplayError("Raw payload byte length mismatch")
            if not self._payload_matches_candle(raw_payload, item["source_endpoint"], candle):
                raise PITReplayError("Raw payload does not contain matching candle values")
            if max(recorded_observed, available, received) > cutoff:
                raise PITReplayError("Evidence became available after as_of cutoff")

        return PITReplayAudit(
            True, cutoff.isoformat(), len(candles), len(evidence), "PIT_GATED_RESEARCH"
        )


def run_pit_replay(
    store: OHLCVDatasetStore,
    symbol: str,
    timeframe: str,
    *,
    as_of: datetime,
    mode: str = "agent",
    parameters=None,
    start_index: int = 50,
    funding_rate_by_timestamp=None,
) -> PITReplayResult:
    """Run replay only after every candle passes the PIT evidence gate."""
    if mode not in {"agent", "strategy"}:
        raise ValueError("mode must be 'agent' or 'strategy'")
    candles = store.get_candles(symbol, timeframe)
    evidence = store.get_candle_evidence(symbol, timeframe)
    audit = PITReplayGate().validate(candles, evidence, as_of=as_of, store=store)
    if mode == "agent":
        result = run_agent_replay(
            candles,
            parameters=parameters,
            start_index=start_index,
            funding_rate_by_timestamp=funding_rate_by_timestamp,
        )
    else:
        result = run_backtest(
            candles,
            parameters=parameters,
            start_index=start_index,
            funding_rate_by_timestamp=funding_rate_by_timestamp,
        )
    return PITReplayResult(audit, result)
