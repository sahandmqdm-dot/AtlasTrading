from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas.market_data.trade_integrity import TradeObservation
from atlas.market_data.trade_journal import TradeJournal
from atlas.research.public_trade_collection import PublicTradeCollectionService


class FakeProvider:
    name = "test-exchange"

    def __init__(self, rows):
        self.rows = rows

    def fetch_public_trades(self, symbol, *, limit=None):
        return self.rows


def make_trade(*, trade_id="x-1", seconds_old=1):
    now = datetime.now(UTC)
    return TradeObservation(
        source="test-exchange",
        instrument="BTCUSDT",
        channel="rest_recent_trades",
        trade_id=trade_id,
        event_time=now - timedelta(seconds=seconds_old),
        received_at=now - timedelta(milliseconds=100),
        processed_at=now - timedelta(milliseconds=50),
        timestamp_precision="ms",
        price=Decimal("100"),
        quantity=Decimal("0.1"),
        side="buy",
        source_clock="TEST_EXCHANGE_TIME",
        raw_payload_hash="b" * 64,
        raw_payload={"id": trade_id},
    )


def test_public_trade_collection_persists_and_reports_pit_state(tmp_path):
    journal = TradeJournal(tmp_path / "trades.sqlite3")
    service = PublicTradeCollectionService(FakeProvider([make_trade()]), journal)
    result = service.collect_once("BTCUSDT")
    assert result["status"] == "COLLECTED"
    assert result["integrity_state"] == "PASS"
    assert result["pit_eligible"] is True
    assert journal.count() == 1


def test_public_trade_collection_persists_but_blocks_missing_id(tmp_path):
    journal = TradeJournal(tmp_path / "trades.sqlite3")
    service = PublicTradeCollectionService(FakeProvider([make_trade(trade_id=None)]), journal)
    result = service.collect_once("BTCUSDT")
    assert result["status"] == "COLLECTED"
    assert result["integrity_state"] == "BLOCKED"
    assert result["pit_eligible"] is False
    assert journal.count() == 1


def test_public_trade_collection_rejects_provider_without_method(tmp_path):
    import pytest

    with pytest.raises(TypeError, match="fetch_public_trades"):
        PublicTradeCollectionService(object(), TradeJournal(tmp_path / "trades.sqlite3"))
