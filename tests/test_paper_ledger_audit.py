from datetime import UTC, datetime

from atlas.trading.ledger import PaperLedger
from atlas.trading.models import Direction
from scripts.android.paper_ledger_audit import audit


def test_read_only_paper_ledger_audit_reports_integrity_and_signal_index(tmp_path):
    path = tmp_path / "audit.sqlite3"
    ledger = PaperLedger(path)
    ledger.open_position(
        symbol="BTC-USDT-SWAP", timeframe="15m", direction=Direction.LONG,
        price=100, stop_loss=95, take_profit=110,
        timestamp=datetime.now(UTC), signal_id="audit:signal:1",
    )
    ledger.close()

    result = audit(path)
    assert result["read_only"] is True
    assert result["passed"] is True
    assert result["counts"]["total"] == 1
    assert result["counts"]["open_count"] == 1
    assert result["checks"]["signal_id_unique_index"] is True
    assert result["checks"]["foreign_keys_enabled_for_audit"] is True
    assert result["synchronous_level"] == 2
