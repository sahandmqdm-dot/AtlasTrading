import pytest
from atlas.trading.bot_ledger import BotLedger


def test_bot_isolation_and_realized_metrics():
    ledger = BotLedger(":memory:", fee_rate=0.001, slippage_rate=0)
    try:
        ledger.open_position(bot_id="alpha", symbol="BTC", timeframe="5m",
                           direction="LONG", entry_price=100, quantity=2)
        ledger.open_position(bot_id="beta", symbol="BTC", timeframe="5m",
                           direction="SHORT", entry_price=100, quantity=1)
        closed = ledger.close_position(bot_id="alpha", symbol="BTC", exit_price=110)
        assert closed["net_pnl"] == pytest.approx(19.58)
        assert ledger.summary("alpha")["trades"] == 1
        assert ledger.summary("alpha")["wins"] == 1
        assert ledger.summary("beta")["trades"] == 0
        assert len(ledger.open_positions("beta")) == 1
    finally:
        ledger.close()


def test_bot_symbol_unique_but_other_bot_can_hold_same_symbol():
    ledger = BotLedger(":memory:", fee_rate=0, slippage_rate=0)
    try:
        ledger.open_position(bot_id="a", symbol="eth", timeframe="1h",
                            direction="SHORT", entry_price=200, quantity=1)
        ledger.open_position(bot_id="b", symbol="ETH", timeframe="1h",
                            direction="LONG", entry_price=200, quantity=1)
        with pytest.raises(Exception):
            ledger.open_position(bot_id="a", symbol="ETH", timeframe="1h",
                                direction="LONG", entry_price=200, quantity=1)
    finally:
        ledger.close()


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf"), True, "5"])
def test_rejects_invalid_quantity(bad):
    ledger = BotLedger(":memory:")
    try:
        with pytest.raises(ValueError):
            ledger.open_position(bot_id="x", symbol="BTC", timeframe="1m",
                direction="LONG", entry_price=100, quantity=bad)
    finally:
        ledger.close()


def test_short_pnl_accounts_slippage_and_both_fees():
    ledger = BotLedger(":memory:", fee_rate=0.001, slippage_rate=0.001)
    try:
        ledger.open_position(bot_id="s", symbol="BTC", timeframe="1m",
            direction="SHORT", entry_price=100, quantity=1)
        closed = ledger.close_position(bot_id="s", symbol="BTC", exit_price=90)
        assert closed["gross_pnl"] > 0
        assert closed["net_pnl"] < closed["gross_pnl"]
        assert closed["entry_price"] == pytest.approx(99.9)
        assert closed["exit_price"] == pytest.approx(90.09)
    finally:
        ledger.close()


def test_close_failure_rolls_back():
    ledger = BotLedger(":memory:", fee_rate=0, slippage_rate=0)
    try:
        ledger.open_position(bot_id="a", symbol="BTC", timeframe="5m",
            direction="LONG", entry_price=100, quantity=1)
        ledger.db.execute("""CREATE TRIGGER fail_close BEFORE INSERT ON bot_trade_events
          WHEN NEW.event='CLOSE' BEGIN SELECT RAISE(ABORT,'forced'); END""")
        with pytest.raises(Exception, match="forced"):
            ledger.close_position(bot_id="a", symbol="BTC", exit_price=105)
        assert len(ledger.open_positions("a")) == 1
    finally:
        ledger.close()


def test_signal_idempotency_unique_per_bot():
    ledger = BotLedger(":memory:", fee_rate=0, slippage_rate=0)
    try:
        ledger.open_position(bot_id="one", symbol="BTC", timeframe="1m",
            direction="LONG", entry_price=100, quantity=1, signal_id="sig-1")
        with pytest.raises(Exception):
            ledger.open_position(bot_id="one", symbol="ETH", timeframe="1m",
                direction="LONG", entry_price=10, quantity=1, signal_id="sig-1")
        # Same signal identifier is isolated by bot namespace.
        ledger.open_position(bot_id="two", symbol="BTC", timeframe="1m",
            direction="SHORT", entry_price=100, quantity=1, signal_id="sig-1")
    finally:
        ledger.close()


def test_summary_drawdown_uses_closed_net_equity_curve():
    ledger = BotLedger(":memory:", fee_rate=0, slippage_rate=0)
    try:
        for sym, entry, exit_ in (("BTC", 100, 110), ("ETH", 100, 90), ("XRP", 100, 105)):
            ledger.open_position(bot_id="test", symbol=sym, timeframe="1m",
                direction="LONG", entry_price=entry, quantity=1)
            ledger.close_position(bot_id="test", symbol=sym, exit_price=exit_)
        stats = ledger.summary("test")
        assert stats["net_pnl"] == pytest.approx(5)
        assert stats["max_drawdown_abs"] == pytest.approx(10)
        assert stats["equity_curve"] == [10, 0, 5]
    finally:
        ledger.close()


def test_mark_triggers_long_stop_and_stop_first_if_both_crossed():
    ledger = BotLedger(':memory:', fee_rate=0, slippage_rate=0)
    try:
        ledger.open_position(bot_id='l', symbol='BTC', timeframe='1m', direction='LONG',
                           entry_price=100, quantity=1, stop_price=95, take_profit=105)
        closed = ledger.update_mark(symbol='BTC', mark_price=94)
        assert len(closed) == 1 and closed[0]['status'] == 'CLOSED'
        assert closed[0]['exit_price'] == 95
        assert closed[0]['net_pnl'] == -5
    finally:
        ledger.close()


def test_short_take_profit_and_funding_accounting():
    ledger = BotLedger(':memory:', fee_rate=0, slippage_rate=0)
    try:
        ledger.open_position(bot_id='s', symbol='ETH', timeframe='5m', direction='SHORT',
                           entry_price=100, quantity=2, stop_price=110, take_profit=90)
        ledger.update_mark(symbol='ETH', mark_price=89)
        stats = ledger.mark_to_market('s')
        assert stats['open_count'] == 0
        assert stats['realized_net_pnl'] == 20
        ledger.open_position(bot_id='s', symbol='XRP', timeframe='5m', direction='SHORT',
                           entry_price=100, quantity=2)
        ledger.update_mark(symbol='XRP', mark_price=100)
        assert ledger.apply_funding(symbol='XRP', funding_rate=0.01) == 1
        openp = ledger.open_positions('s')[0]
        assert openp['funding_paid'] == -2  # short receives positive funding
        assert ledger.mark_to_market('s')['unrealized_net_pnl'] == 2
    finally:
        ledger.close()


def test_batch_open_is_atomic_on_duplicate_signal():
    ledger = BotLedger(':memory:', fee_rate=0, slippage_rate=0)
    try:
        ledger.open_position(bot_id='existing', symbol='BTC', timeframe='1m', direction='LONG',
                           entry_price=100, quantity=1, signal_id='already')
        batch = [
            dict(bot_id='one', symbol='ETH', timeframe='1m', direction='LONG', entry_price=100, quantity=1, signal_id='new'),
            dict(bot_id='existing', symbol='XRP', timeframe='1m', direction='LONG', entry_price=100, quantity=1, signal_id='already'),
        ]
        with pytest.raises(Exception):
            ledger.open_positions_batch(batch)
        assert not ledger.open_positions('one')
        assert len(ledger.open_positions('existing')) == 1
    finally:
        ledger.close()


def test_close_position_includes_funding_charges_or_credits():
    ledger = BotLedger(':memory:', fee_rate=0, slippage_rate=0)
    try:
        ledger.open_position(bot_id='l', symbol='BTC', timeframe='1m', direction='LONG', entry_price=100, quantity=1)
        ledger.update_mark(symbol='BTC', mark_price=100)
        ledger.apply_funding(symbol='BTC', funding_rate=0.01)
        closed = ledger.close_position(bot_id='l', symbol='BTC', exit_price=100)
        assert closed['funding_paid'] == 1
        assert closed['net_pnl'] == -1
        assert ledger.summary('l')['funding_paid_net'] == 1
    finally:
        ledger.close()


def test_mark_to_market_reports_fresh_and_stale_marks():
    from datetime import UTC, datetime, timedelta
    ledger = BotLedger(":memory:", fee_rate=0, slippage_rate=0)
    try:
        now = datetime.now(UTC)
        ledger.open_position(bot_id="fresh", symbol="BTC", timeframe="1m", direction="LONG",
                           entry_price=100, quantity=1, timestamp=now)
        fresh = ledger.mark_to_market("fresh", now=now, max_mark_age_seconds=60)
        assert fresh["marks_fresh"] is True
        assert fresh["stale_mark_count"] == 0
        ledger.db.execute("UPDATE bot_positions SET mark_updated_at=? WHERE bot_id='fresh'",
                          ((now - timedelta(minutes=5)).isoformat(),))
        stale = ledger.mark_to_market("fresh", now=now, max_mark_age_seconds=60)
        assert stale["marks_fresh"] is False
        assert stale["stale_mark_count"] == 1
        assert stale["oldest_mark_age_seconds"] == pytest.approx(300)
    finally:
        ledger.close()


def test_mark_to_market_flags_missing_and_future_timestamps():
    from datetime import UTC, datetime, timedelta
    ledger = BotLedger(":memory:", fee_rate=0, slippage_rate=0)
    try:
        now = datetime.now(UTC)
        ledger.open_positions_batch([
            dict(bot_id="missing", symbol="BTC", timeframe="1m", direction="LONG", entry_price=100, quantity=1),
            dict(bot_id="future", symbol="ETH", timeframe="1m", direction="LONG", entry_price=100, quantity=1),
        ], timestamp=now)
        ledger.db.execute("UPDATE bot_positions SET mark_updated_at=NULL WHERE bot_id='missing'")
        ledger.db.execute("UPDATE bot_positions SET mark_updated_at=? WHERE bot_id='future'",
                          ((now + timedelta(seconds=5)).isoformat(),))
        assert ledger.mark_to_market("missing", now=now)["marks_fresh"] is False
        assert ledger.mark_to_market("future", now=now)["marks_fresh"] is False
        with pytest.raises(ValueError):
            ledger.mark_to_market("future", max_mark_age_seconds=0)
    finally:
        ledger.close()



def test_funding_event_is_idempotent_across_retries():
    ledger = BotLedger(":memory:", fee_rate=0, slippage_rate=0)
    try:
        from datetime import UTC, datetime
        opened_time = datetime(2026, 11, 30, 7, 0, tzinfo=UTC)
        ledger.open_position(bot_id="long", symbol="BTC", timeframe="8h",
            direction="LONG", entry_price=100, quantity=2, timestamp=opened_time)
        ledger.open_position(bot_id="short", symbol="BTC", timeframe="8h",
            direction="SHORT", entry_price=100, quantity=1, timestamp=opened_time)
        funding_time = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
        first = ledger.apply_funding(symbol="BTC", funding_rate=0.01,
            timestamp=funding_time, funding_event_id="btc-2026-11-30T08:00Z")
        retry = ledger.apply_funding(symbol="BTC", funding_rate=0.01,
            timestamp=funding_time, funding_event_id="btc-2026-11-30T08:00Z")
        assert first == 2
        assert retry == 0
        positions = {p["bot_id"]: p for p in ledger.open_positions()}
        assert positions["long"]["funding_paid"] == pytest.approx(2)
        assert positions["short"]["funding_paid"] == pytest.approx(-1)
        assert ledger.db.execute("SELECT COUNT(*) FROM bot_trade_events WHERE event='FUNDING'").fetchone()[0] == 2
    finally:
        ledger.close()


def test_funding_event_id_collision_rejects_different_payload():
    ledger = BotLedger(":memory:", fee_rate=0, slippage_rate=0)
    try:
        ledger.open_position(bot_id="a", symbol="BTC", timeframe="8h",
            direction="LONG", entry_price=100, quantity=1)
        ledger.apply_funding(symbol="BTC", funding_rate=0.01, funding_event_id="event-1")
        with pytest.raises(ValueError, match="reused"):
            ledger.apply_funding(symbol="ETH", funding_rate=0.01, funding_event_id="event-1")
        assert ledger.open_positions("a")[0]["funding_paid"] == pytest.approx(1)
    finally:
        ledger.close()


def test_funding_event_does_not_charge_positions_opened_after_settlement(tmp_path):
    from datetime import datetime, timezone
    ledger = BotLedger(tmp_path / "funding_time.sqlite")
    before = datetime(2026, 11, 30, 7, 0, tzinfo=timezone.utc)
    settlement = datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)
    after = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)
    ledger.open_position(bot_id="before", symbol="BTC", timeframe="1h",
                        direction="LONG", entry_price=100, quantity=1, timestamp=before)
    ledger.open_position(bot_id="after", symbol="BTC", timeframe="1h",
                        direction="LONG", entry_price=100, quantity=1, timestamp=after)
    assert ledger.apply_funding(symbol="BTC", funding_rate=0.01,
                               timestamp=settlement, funding_event_id="btc-0800") == 1
    positions = {row["bot_id"]: row for row in ledger.open_positions()}
    assert positions["before"]["funding_paid"] > 0
    assert positions["after"]["funding_paid"] == 0
    ledger.close()


def test_batch_signal_idempotency_persists_after_position_is_closed():
    import sqlite3
    import pytest
    from datetime import datetime, timezone
    from atlas.trading.bot_ledger import BotLedger

    ledger = BotLedger(":memory:", fee_rate=0.0, slippage_rate=0.0)
    opened_at = datetime.now(timezone.utc)
    row = {
        "bot_id": "bot_a", "symbol": "BTCUSDT", "timeframe": "15m",
        "direction": "LONG", "entry_price": 100.0, "quantity": 0.1,
        "signal_id": "chief-persistent-idempotency", "stop_price": 99.0,
        "take_profit": 102.0,
    }
    try:
        opened = ledger.open_positions_batch([row], timestamp=opened_at)
        assert len(opened) == 1
        ledger.close_position(bot_id="bot_a", symbol="BTCUSDT", exit_price=101.0)
        duplicate = dict(row, bot_id="bot_b")
        with pytest.raises(sqlite3.IntegrityError, match="duplicate signal_id"):
            ledger.open_positions_batch([duplicate], timestamp=opened_at)
        assert ledger.open_positions() == []
    finally:
        ledger.close()
