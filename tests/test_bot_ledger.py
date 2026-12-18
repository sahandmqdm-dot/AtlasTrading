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
