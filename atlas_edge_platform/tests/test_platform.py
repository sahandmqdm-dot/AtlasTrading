import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from atlas_edge.adapters.centrifugo import NobitexCentrifugoPlan
from atlas_edge.adapters.nobitex import NobitexPublicAdapter
from atlas_edge.clock import ClockSample
from atlas_edge.domain import EventKind, MarketEvent, MarketType
from atlas_edge.quality import validate_event
from atlas_edge.storage import EventStore
from atlas_edge.transfer import TransferError, TransferManager


def trusted_sample(now):
    evidence = {
        "schema": "atlas.clock-authority.evidence.v1",
        "captured_at_utc": now.isoformat(),
        "clock_source": "chrony",
        "trusted": True,
        "stratum": 2,
        "leap_status": "Normal",
        "selected_source": "^* 192.0.2.1",
        "tracking_output_sha256": "a" * 64,
        "sources_output_sha256": "b" * 64,
    }
    canonical = json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    evidence_id = hashlib.sha256(canonical.encode()).hexdigest()
    return ClockSample(now.isoformat(), 123, "chrony", True, evidence_id, evidence)


class PlatformTests(unittest.TestCase):
    def event(self, **kw):
        now = datetime.now(UTC)
        return MarketEvent.create(
            "test",
            "BTCUSDT",
            MarketType.PERPETUAL,
            EventKind.ORDERBOOK,
            {"bids": [["1", "2"]]},
            kw.pop("ts", int(now.timestamp() * 1000)),
            "unit-test",
            raw_payload={"bids": [["1", "2"]]},
            clock_sample=trusted_sample(now),
            **kw,
        )

    def test_fresh_event(self):
        self.assertTrue(validate_event(self.event()).pit_eligible)

    def test_backfill_not_pit(self):
        r = validate_event(self.event(is_backfill=True))
        self.assertFalse(r.pit_eligible)
        self.assertIn("BACKFILL_NOT_PIT", r.reasons)

    def test_missing_timestamp_rejected(self):
        e = self.event()
        e = MarketEvent(
            e.event_id,
            e.venue,
            e.symbol,
            e.market_type,
            e.kind,
            None,
            e.received_at,
            e.available_at,
            e.observed_at,
            e.source,
            e.payload_json,
        )
        self.assertFalse(validate_event(e).accepted)

    def test_idempotent_storage(self):
        with tempfile.TemporaryDirectory() as d:
            s = EventStore(Path(d) / "db.sqlite3")
            e = self.event()
            self.assertTrue(s.append(e))
            self.assertFalse(s.append(e))
            self.assertEqual(s.integrity_check(), "ok")

    def test_transfer_ack_gate(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "src.db"
            c = sqlite3.connect(src)
            c.execute(
                "create table market_events(event_id TEXT PRIMARY KEY,payload_json TEXT NOT NULL)"
            )
            c.execute("insert into market_events values(?,?)", ("evt-1", '{"bids":[["1","2"]]}'))
            c.commit()
            c.close()
            m = TransferManager(src, Path(d) / "spool")
            meta = m.create_batch("batch-test-a")
            with self.assertRaises(TransferError):
                m.acknowledge_and_purge("batch-test-a", {"batch_id": "wrong"})
            self.assertTrue(Path(meta["path"]).exists())
            self.assertTrue(src.exists())
            with closing(sqlite3.connect(src)) as c:
                self.assertEqual(c.execute("select count(*) from market_events").fetchone()[0], 1)
            ack = {
                "batch_id": "batch-test-a",
                "sha256": meta["sha256"],
                "byte_count": meta["byte_count"],
                "imported_event_count": meta["event_count"],
                "readback_hash": meta["expected_readback_hash"],
                "status": "IMPORTED",
                "acknowledged_at": "2026-12-20T20:00:00+00:00",
            }
            m.acknowledge_and_purge("batch-test-a", ack)
            self.assertTrue(src.exists())
            with closing(sqlite3.connect(src)) as c:
                self.assertEqual(c.execute("select count(*) from market_events").fetchone()[0], 1)

    def test_nobitex_book_rejects_crossed_market(self):
        adapter = NobitexPublicAdapter()
        with self.assertRaises(ValueError):
            adapter.normalize_orderbook(
                "BTCIRT",
                {"bids": [["101", "1"]], "asks": [["100", "1"]], "lastUpdate": 1760000000000},
            )

    def test_channel_plan(self):
        self.assertEqual(
            NobitexCentrifugoPlan.orderbook("BTCIRT", 24, 100).channel,
            "public:orderbook-BTCIRT-24-100ms",
        )
        with self.assertRaises(ValueError):
            NobitexCentrifugoPlan.orderbook("BTCIRT", 10, 100)


if __name__ == "__main__":
    unittest.main()


class TimestampSemanticsTests(unittest.TestCase):
    def test_observed_before_received_is_valid_network_latency(self):
        from dataclasses import replace
        from datetime import timedelta

        e = MarketEvent.create(
            "test",
            "BTCUSDT",
            MarketType.PERPETUAL,
            EventKind.ORDERBOOK,
            {"bids": [["1", "2"]]},
            int(datetime.now(UTC).timestamp() * 1000),
            "unit-test",
        )
        e = replace(e, observed_at=(datetime.now(UTC) - timedelta(milliseconds=250)).isoformat())
        self.assertTrue(validate_event(e).accepted)

    def test_available_before_received_is_valid_network_latency(self):
        from dataclasses import replace
        from datetime import timedelta

        now = datetime.now(UTC)
        e = MarketEvent.create(
            "test",
            "BTCUSDT",
            MarketType.PERPETUAL,
            EventKind.ORDERBOOK,
            {"bids": [["1", "2"]]},
            int((now - timedelta(seconds=2)).timestamp() * 1000),
            "unit-test",
        )
        e = replace(e, available_at=(now - timedelta(seconds=1)).isoformat())
        result = validate_event(e)
        self.assertTrue(result.accepted)

    def test_old_observed_time_is_valid_when_published_recently(self):
        from dataclasses import replace
        from datetime import timedelta

        now = datetime.now(UTC)
        e = MarketEvent.create(
            "test",
            "BTCUSDT",
            MarketType.PERPETUAL,
            EventKind.ORDERBOOK,
            {"bids": [["1", "2"]]},
            int((now - timedelta(seconds=20)).timestamp() * 1000),
            "unit-test",
        )
        e = replace(e, available_at=(now - timedelta(milliseconds=200)).isoformat())
        result = validate_event(e)
        self.assertTrue(result.accepted)

    def test_stale_available_time_is_rejected(self):
        from dataclasses import replace
        from datetime import timedelta

        now = datetime.now(UTC)
        e = MarketEvent.create(
            "test",
            "BTCUSDT",
            MarketType.PERPETUAL,
            EventKind.ORDERBOOK,
            {"bids": [["1", "2"]]},
            int((now - timedelta(seconds=6)).timestamp() * 1000),
            "unit-test",
        )
        e = replace(e, available_at=(now - timedelta(seconds=6)).isoformat())
        result = validate_event(e)
        self.assertFalse(result.accepted)
        self.assertIn("STALE_EVENT", result.reasons)

    def test_available_must_not_precede_observed_by_more_than_tolerance(self):
        from dataclasses import replace
        from datetime import timedelta

        now = datetime.now(UTC)
        e = MarketEvent.create(
            "test",
            "BTCUSDT",
            MarketType.PERPETUAL,
            EventKind.ORDERBOOK,
            {"bids": [["1", "2"]]},
            int((now - timedelta(seconds=1)).timestamp() * 1000),
            "unit-test",
        )
        e = replace(e, available_at=(now - timedelta(seconds=3)).isoformat())
        result = validate_event(e)
        self.assertFalse(result.accepted)
        self.assertIn("AVAILABLE_BEFORE_OBSERVED", result.reasons)

    def test_observed_after_received_beyond_tolerance_is_rejected(self):
        from dataclasses import replace
        from datetime import timedelta

        e = MarketEvent.create(
            "test",
            "BTCUSDT",
            MarketType.PERPETUAL,
            EventKind.ORDERBOOK,
            {"bids": [["1", "2"]]},
            int(datetime.now(UTC).timestamp() * 1000),
            "unit-test",
        )
        e = replace(e, observed_at=(datetime.now(UTC) + timedelta(seconds=3)).isoformat())
        result = validate_event(e)
        self.assertFalse(result.accepted)
        self.assertIn("OBSERVED_AFTER_RECEIVED", result.reasons)
