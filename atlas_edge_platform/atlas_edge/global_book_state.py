"""Sequence-safe public USDT-perpetual order-book state machines."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation


class BookSequenceError(RuntimeError):
    pass


class BookPayloadError(RuntimeError):
    pass


def _d(value, field):
    try:
        out = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise BookPayloadError(f"invalid_{field}") from exc
    if not out.is_finite():
        raise BookPayloadError(f"non_finite_{field}")
    return out


class _BookState:
    venue = "unknown"

    def __init__(self, symbol: str, depth: int = 50):
        if depth < 1 or depth > 1000:
            raise ValueError("book_depth_out_of_range")
        self.symbol = symbol
        self.depth = depth
        self.bids: dict[Decimal, Decimal] = {}
        self.asks: dict[Decimal, Decimal] = {}
        self.sequence: int | None = None
        self.exchange_ts_ms: int | None = None
        self.available_at_ms: int | None = None
        self.valid = False
        self.snapshot_id: str | None = None

    def _load_sides(self, bids, asks, size_index=1):
        self.bids = self._parse_levels(bids, size_index)
        self.asks = self._parse_levels(asks, size_index)
        if not self.bids or not self.asks or max(self.bids) >= min(self.asks):
            raise BookPayloadError("empty_or_crossed_orderbook")
        self._trim()

    @staticmethod
    def _parse_levels(rows, size_index=1):
        if not isinstance(rows, list):
            raise BookPayloadError("book_side_not_list")
        out = {}
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) <= size_index:
                raise BookPayloadError("invalid_book_level")
            price = _d(row[0], "price")
            size = _d(row[size_index], "size")
            if price <= 0 or size < 0:
                raise BookPayloadError("invalid_book_level_value")
            if size > 0:
                out[price] = size
        return out

    @staticmethod
    def _apply(book, rows, size_index=1):
        if not isinstance(rows, list):
            raise BookPayloadError("delta_side_not_list")
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) <= size_index:
                raise BookPayloadError("invalid_book_delta")
            price = _d(row[0], "price")
            size = _d(row[size_index], "size")
            if price <= 0 or size < 0:
                raise BookPayloadError("invalid_book_delta_value")
            if size == 0:
                book.pop(price, None)
            else:
                book[price] = size

    def _trim(self):
        self.bids = dict(sorted(self.bids.items(), reverse=True)[:self.depth])
        self.asks = dict(sorted(self.asks.items())[:self.depth])

    def as_payload(self, source):
        if not self.valid or self.sequence is None or self.exchange_ts_ms is None:
            raise BookPayloadError("book_not_sequence_valid")
        return {
            "venue": self.venue,
            "symbol": self.symbol,
            "market_type": "PERPETUAL",
            "bids": [[format(p, "f"), format(s, "f")] for p, s in sorted(self.bids.items(), reverse=True)],
            "asks": [[format(p, "f"), format(s, "f")] for p, s in sorted(self.asks.items())],
            "exchange_ts_ms": self.exchange_ts_ms,
            "available_at_ms": self.available_at_ms or self.exchange_ts_ms,
            "sequence": str(self.sequence),
            "snapshot_id": self.snapshot_id,
            "source": source,
            "sequence_valid": True,
        }


class BitgetBookState(_BookState):
    venue = "bitget"

    def apply_message(self, message):
        if not isinstance(message, dict):
            raise BookPayloadError("bitget_message_not_object")
        action = message.get("action")
        rows = message.get("data")
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            raise BookPayloadError("bitget_data_missing")
        row = rows[0]
        seq = int(row.get("seq", 0))
        ts = int(row.get("ts", message.get("ts", 0)))
        if seq <= 0 or ts <= 0:
            raise BookPayloadError("bitget_sequence_or_timestamp_missing")
        if action == "snapshot":
            self._load_sides(row.get("b", row.get("bids", [])), row.get("a", row.get("asks", [])))
            self.sequence = seq
            self.exchange_ts_ms = ts
            self.available_at_ms = int(message.get("ts", ts))
            self.snapshot_id = str(seq)
            self.valid = True
            return self.as_payload("websocket_snapshot")
        if action != "update" or not self.valid or self.sequence is None:
            raise BookSequenceError("bitget_snapshot_required")
        pseq = int(row.get("pseq", -1))
        if pseq != self.sequence:
            self.valid = False
            raise BookSequenceError(f"bitget_gap:expected_pseq={self.sequence}:got={pseq}")
        self._apply(self.bids, row.get("b", row.get("bids", [])))
        self._apply(self.asks, row.get("a", row.get("asks", [])))
        if not self.bids or not self.asks or max(self.bids) >= min(self.asks):
            self.valid = False
            raise BookPayloadError("bitget_book_invalid_after_update")
        self.sequence = seq
        self.exchange_ts_ms = ts
        self.available_at_ms = int(message.get("ts", ts))
        self._trim()
        return self.as_payload("websocket_incremental")


class MexcBookState(_BookState):
    venue = "mexc"

    def load_snapshot(self, payload):
        if not isinstance(payload, dict):
            raise BookPayloadError("mexc_snapshot_not_object")
        version = int(payload.get("version", 0))
        ts = int(payload.get("timestamp", 0))
        if version <= 0 or ts <= 0:
            raise BookPayloadError("mexc_snapshot_metadata_missing")
        self._load_sides(payload.get("bids", []), payload.get("asks", []), size_index=1)
        self.sequence = version
        self.exchange_ts_ms = ts
        self.available_at_ms = ts
        self.snapshot_id = str(version)
        self.valid = True
        return self.as_payload("rest_snapshot")

    def apply_message(self, message):
        if not isinstance(message, dict) or message.get("channel") != "push.depth":
            raise BookPayloadError("mexc_depth_message_invalid")
        data = message.get("data")
        if not isinstance(data, dict) or not self.valid or self.sequence is None:
            raise BookSequenceError("mexc_snapshot_required")
        begin = int(data.get("begin", data.get("version", 0)))
        end = int(data.get("end", data.get("version", 0)))
        if begin <= 0 or end < begin:
            raise BookPayloadError("mexc_sequence_range_invalid")
        if end <= self.sequence:
            return None
        expected = self.sequence + 1
        if begin > expected:
            self.valid = False
            raise BookSequenceError(f"mexc_gap:expected={expected}:received={begin}-{end}")
        # MEXC push.depth rows are [price, order_count, order_quantity].
        self._apply(self.bids, data.get("bids", []), size_index=2)
        self._apply(self.asks, data.get("asks", []), size_index=2)
        if not self.bids or not self.asks or max(self.bids) >= min(self.asks):
            self.valid = False
            raise BookPayloadError("mexc_book_invalid_after_update")
        self.sequence = end
        event_ts = data.get("cts") or message.get("ts", 0)
        self.exchange_ts_ms = int(event_ts or 0)
        self.available_at_ms = int(message.get("ts") or self.exchange_ts_ms)
        self._trim()
        return self.as_payload("websocket_incremental")

    def recover_from_commits(self, commits, target_message):
        """Bridge a sequence gap with MEXC's ordered depth_commits endpoint."""
        if not isinstance(commits, list) or not isinstance(target_message, dict):
            raise BookPayloadError("mexc_commits_recovery_schema")
        target_data = target_message.get("data") or {}
        target_version = int(target_data.get("end", target_data.get("version", 0)))
        target_ts = int(target_message.get("ts") or 0)
        if self.sequence is None or target_version <= self.sequence:
            raise BookSequenceError("mexc_commits_recovery_target_invalid")

        ordered = sorted(
            (item for item in commits if isinstance(item, dict)),
            key=lambda item: int(item.get("end", item.get("version", 0))),
        )
        self.valid = True
        try:
            for commit in ordered:
                version = int(commit.get("end", commit.get("version", 0)))
                if version <= self.sequence or version > target_version:
                    continue
                self.apply_message({
                    "channel": "push.depth",
                    "data": commit,
                    "ts": target_ts,
                })
            if self.sequence < target_version:
                self.apply_message(target_message)
            if self.sequence != target_version:
                raise BookSequenceError(
                    f"mexc_commits_incomplete:expected={target_version}:actual={self.sequence}"
                )
            self.exchange_ts_ms = int(target_data.get("cts") or target_ts)
            self.available_at_ms = target_ts
            self.valid = True
            return self.as_payload("mexc_depth_commits_recovery")
        except Exception:
            self.valid = False
            raise


class KucoinFuturesBookState(_BookState):
    venue = "kucoin"

    def load_snapshot(self, payload):
        if not isinstance(payload, dict) or payload.get("symbol") != self.symbol:
            raise BookPayloadError("kucoin_snapshot_symbol_mismatch")
        sequence = int(payload.get("sequence", 0))
        raw_ts = payload.get("ts")
        ts = int(raw_ts) // 1_000_000 if raw_ts is not None else 0
        if sequence <= 0 or ts <= 0:
            raise BookPayloadError("kucoin_snapshot_metadata_missing")
        self._load_sides(payload.get("bids", []), payload.get("asks", []))
        self.sequence = sequence
        self.exchange_ts_ms = ts
        self.available_at_ms = ts
        self.snapshot_id = str(sequence)
        self.valid = True
        return self.as_payload("rest_snapshot")

    def apply_message(self, message):
        if not isinstance(message, dict) or message.get("type") != "message":
            raise BookPayloadError("kucoin_message_invalid")
        data = message.get("data")
        if not isinstance(data, dict) or not self.valid or self.sequence is None:
            raise BookSequenceError("kucoin_snapshot_required")
        seq = int(data.get("sequence", message.get("sn", 0)))
        if seq <= self.sequence:
            return None
        if seq != self.sequence + 1:
            self.valid = False
            raise BookSequenceError(f"kucoin_gap:expected={self.sequence + 1}:got={seq}")
        change = data.get("change")
        if not isinstance(change, str):
            raise BookPayloadError("kucoin_change_missing")
        parts = change.split(",")
        if len(parts) != 3:
            raise BookPayloadError("kucoin_change_format_invalid")
        price, side, size = parts
        target = self.bids if side.lower() in ("buy", "bid") else self.asks if side.lower() in ("sell", "ask") else None
        if target is None:
            raise BookPayloadError("kucoin_change_side_invalid")
        self._apply(target, [[price, size]])
        if not self.bids or not self.asks or max(self.bids) >= min(self.asks):
            self.valid = False
            raise BookPayloadError("kucoin_book_invalid_after_update")
        self.sequence = seq
        raw_ts = data.get("timestamp", data.get("ts"))
        self.exchange_ts_ms = int(raw_ts) // 1_000_000 if raw_ts and int(raw_ts) > 10**15 else int(raw_ts or 0)
        self.available_at_ms = self.exchange_ts_ms
        self._trim()
        return self.as_payload("websocket_incremental")