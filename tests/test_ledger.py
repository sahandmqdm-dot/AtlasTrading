from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from atlas.trading.ledger import PaperLedger
from atlas.trading.models import Direction, RiskParameters


@pytest.mark.parametrize(
    "field,value",
    [
        ("fixed_quote_notional", float("nan")),
        ("atr_multiple_stop", float("inf")),
        ("fee_rate", float("nan")),
        ("slippage_rate", float("inf")),
        ("max_leverage", float("nan")),
    ],
)
def test_risk_parameters_reject_non_finite_values(field, value):
    params = RiskParameters(**{field: value})
    with pytest.raises(ValueError, match="finite"):
        params.validate()


def test_ledger_lists_open_paper_positions_and_normalizes_symbol():
    ledger = PaperLedger(":memory:")
    try:
        assert ledger.open_positions() == []
        opened = ledger.open_position(
            symbol="btc-usdt-swap",
            timeframe="15m",
            direction=Direction.LONG,
            price=100.0,
            stop_loss=95.0,
            take_profit=110.0,
        )
        rows = ledger.open_positions()
        assert len(rows) == 1
        assert rows[0].symbol == "BTC-USDT-SWAP"
        assert rows[0].position_id == opened.position_id
        ledger.close_position("BTC-USDT-SWAP", exit_price=105.0)
        assert ledger.open_positions() == []
    finally:
        ledger.close()


@pytest.mark.parametrize(
    "price,stop,target",
    [
        (float("nan"), 90.0, 110.0),
        (100.0, float("inf"), 110.0),
        (100.0, 90.0, float("nan")),
    ],
)
def test_ledger_rejects_non_finite_prices(price, stop, target):
    ledger = PaperLedger(":memory:")
    try:
        with pytest.raises(ValueError, match="Invalid position inputs"):
            ledger.open_position(
                symbol="BTC-USDT-SWAP",
                timeframe="15m",
                direction=Direction.LONG,
                price=price,
                stop_loss=stop,
                take_profit=target,
            )
    finally:
        ledger.close()


def test_ledger_symbol_lookup_and_close_are_case_normalized():
    ledger = PaperLedger(":memory:")
    try:
        ledger.open_position(
            symbol="btc-usdt-swap",
            timeframe="15m",
            direction=Direction.LONG,
            price=100,
            stop_loss=95,
            take_profit=110,
        )
        assert ledger.get_open_position("BTC-USDT-SWAP") is not None
        closed = ledger.close_position("btc-usdt-swap", exit_price=101)
        assert closed["status"] == "CLOSED"
    finally:
        ledger.close()


@pytest.mark.parametrize("bad_exit", [float("nan"), float("inf"), 0.0, "invalid"])
def test_ledger_rejects_invalid_exit_prices(bad_exit):
    ledger = PaperLedger(":memory:")
    try:
        ledger.open_position(
            symbol="BTC-USDT-SWAP",
            timeframe="15m",
            direction=Direction.LONG,
            price=100,
            stop_loss=95,
            take_profit=110,
        )
        with pytest.raises(ValueError, match="Exit price"):
            ledger.close_position("BTC-USDT-SWAP", exit_price=bad_exit)
    finally:
        ledger.close()


def test_ledger_open_event_failure_rolls_back_position():
    ledger = PaperLedger(":memory:")
    try:
        ledger.db.execute(
            """CREATE TRIGGER reject_open_event BEFORE INSERT ON paper_events
               WHEN NEW.event='OPEN' BEGIN SELECT RAISE(ABORT, 'event failure'); END"""
        )
        with pytest.raises(Exception, match="event failure"):
            ledger.open_position(
                symbol="BTC-USDT-SWAP",
                timeframe="15m",
                direction=Direction.LONG,
                price=100,
                stop_loss=95,
                take_profit=110,
            )
        assert ledger.db.execute("SELECT COUNT(*) FROM paper_positions").fetchone()[0] == 0
        assert ledger.db.execute("SELECT COUNT(*) FROM paper_events").fetchone()[0] == 0
    finally:
        ledger.close()


def test_ledger_close_event_failure_rolls_back_close():
    ledger = PaperLedger(":memory:")
    try:
        opened = ledger.open_position(
            symbol="BTC-USDT-SWAP",
            timeframe="15m",
            direction=Direction.LONG,
            price=100,
            stop_loss=95,
            take_profit=110,
        )
        ledger.db.execute(
            """CREATE TRIGGER reject_close_event BEFORE INSERT ON paper_events
               WHEN NEW.event='CLOSE' BEGIN SELECT RAISE(ABORT, 'event failure'); END"""
        )
        with pytest.raises(Exception, match="event failure"):
            ledger.close_position("BTC-USDT-SWAP", exit_price=105)
        position = ledger.get_open_position("BTC-USDT-SWAP")
        assert position is not None
        assert position.position_id == opened.position_id
        assert (
            ledger.db.execute("SELECT COUNT(*) FROM paper_events WHERE event='CLOSE'").fetchone()[0]
            == 0
        )
    finally:
        ledger.close()


@pytest.mark.parametrize(
    "field,value",
    [
        ("fixed_quote_notional", "100"),
        ("atr_multiple_stop", True),
        ("reward_risk_ratio", None),
    ],
)
def test_risk_parameters_reject_wrong_types(field, value):
    with pytest.raises(ValueError, match="finite"):
        RiskParameters(**{field: value}).validate()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"timeframe": ""},
        {"direction": "LONG"},
        {"timestamp": datetime(2026, 1, 1)},
    ],
)
def test_ledger_rejects_invalid_open_metadata(kwargs):
    ledger = PaperLedger(":memory:")
    try:
        values = dict(
            symbol="BTC-USDT-SWAP",
            timeframe="15m",
            direction=Direction.LONG,
            price=100,
            stop_loss=95,
            take_profit=110,
        )
        values.update(kwargs)
        with pytest.raises(ValueError):
            ledger.open_position(**values)
        assert ledger.open_positions() == []
    finally:
        ledger.close()


def test_ledger_rejects_naive_close_timestamp():
    ledger = PaperLedger(":memory:")
    try:
        ledger.open_position(
            symbol="BTC-USDT-SWAP",
            timeframe="15m",
            direction=Direction.LONG,
            price=100,
            stop_loss=95,
            take_profit=110,
        )
        with pytest.raises(ValueError, match="timezone-aware"):
            ledger.close_position("BTC-USDT-SWAP", exit_price=100, timestamp=datetime(2026, 1, 1))
        assert ledger.get_open_position("BTC-USDT-SWAP") is not None
    finally:
        ledger.close()


def test_ledger_connection_is_safe_across_streamlit_script_threads():
    ledger = PaperLedger(":memory:")
    try:
        ledger.open_position(
            symbol="BTC-USDT-SWAP",
            timeframe="15m",
            direction=Direction.LONG,
            price=100,
            stop_loss=95,
            take_profit=110,
        )
        # Streamlit may rerun a session script on a different worker thread.
        with ThreadPoolExecutor(max_workers=1) as pool:
            position = pool.submit(ledger.get_open_position, "BTC-USDT-SWAP").result()
            positions = pool.submit(ledger.open_positions).result()
            history = pool.submit(ledger.history).result()
        assert position is not None
        assert len(positions) == 1
        assert len(history) == 1
        assert ledger.get_open_position("BTC-USDT-SWAP") is not None
    finally:
        ledger.close()


def test_attribution_snapshot_roundtrip_is_immutable_and_legacy_rows_remain():
    ledger = PaperLedger(":memory:")
    try:
        opened = ledger.open_position(
            symbol="BTC-USDT-SWAP",
            timeframe="15m",
            direction=Direction.LONG,
            price=100,
            stop_loss=95,
            take_profit=110,
        )
        snapshot = {
            "schema_version": 1,
            "market_regime": "trend",
            "specialists": [{"agent": "trend_agent", "side": "LONG", "score": 0.75}],
        }
        ledger.record_attribution(opened.position_id, snapshot)
        ledger.record_attribution(opened.position_id, {"market_regime": "changed"})
        assert ledger.attribution(opened.position_id) == snapshot
        assert ledger.attribution_history()[0]["attribution"] == snapshot
        ledger.close_position("BTC-USDT-SWAP", exit_price=104)
        attributed = ledger.attribution_history()
        assert attributed[0]["status"] == "CLOSED"
        assert attributed[0]["attribution"] == snapshot
    finally:
        ledger.close()


def test_attribution_rejects_missing_position_and_non_json_snapshot():
    ledger = PaperLedger(":memory:")
    try:
        with pytest.raises(ValueError, match="does not exist"):
            ledger.record_attribution(999, {"valid": True})
        opened = ledger.open_position(
            symbol="BTC-USDT-SWAP",
            timeframe="15m",
            direction=Direction.LONG,
            price=100,
            stop_loss=95,
            take_profit=110,
        )
        with pytest.raises(ValueError):
            ledger.record_attribution(opened.position_id, {"nan": float("nan")})
        assert ledger.attribution(opened.position_id) is None
    finally:
        ledger.close()
