from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.backtesting.engine import run_backtest
from atlas.backtesting.walk_forward import run_walk_forward
from atlas.execution.paper import PaperTradingEngine
from atlas.market_data.base import OHLCV
from atlas.trading.kill_switch import PersistentKillSwitch
from atlas.trading.ledger import PaperLedger
from atlas.trading.models import (
    Direction,
    PaperPosition,
    PositionAction,
    RiskParameters,
    TradeSignal,
)
from atlas.trading.positions import manage_position
from atlas.trading.risk import (
    build_bracket,
    calculate_position_risk,
    estimate_liquidation_price,
    quantity_for_fixed_notional,
)
from atlas.trading.signals import generate_signal


def candles(direction="up", count=180):
    rows = []
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for i in range(count):
        price = 100 + i * 0.25 if direction == "up" else 150 - i * 0.25
        rows.append(
            OHLCV(
                start + timedelta(minutes=15 * i),
                Decimal(str(price - 0.1)),
                Decimal(str(price + 0.4)),
                Decimal(str(price - 0.4)),
                Decimal(str(price)),
                Decimal("1000"),
                "BTC-USDT-SWAP",
                "15m",
                "okx",
            )
        )
    return rows


def test_signal_engine_emits_both_directions_and_keeps_neutral_possible():
    assert generate_signal(candles("up")).direction == Direction.LONG
    assert generate_signal(candles("down")).direction == Direction.SHORT
    assert generate_signal(candles("up"), data_valid=False).direction is None


def test_risk_brackets_and_fixed_notional_ignore_wallet_values():
    p = RiskParameters(fixed_quote_notional=125)
    stop, target = build_bracket(Direction.LONG, 100, 2, p)
    assert stop < 100 < target
    assert quantity_for_fixed_notional(100, p) == 1.25
    risk = calculate_position_risk(Direction.LONG, 100, 95, p)
    assert risk.quote_notional == 125
    assert risk.risk_quote == 6.25
    assert risk.estimated_liquidation_price < 100
    exchange_tiers = [
        {
            "tier": 2,
            "min_size": 0,
            "max_size": 100,
            "maintenance_margin_rate": 0.012,
            "initial_margin_rate": 0.02,
            "max_leverage": 50,
            "source": "okx_public_position_tiers",
        }
    ]
    tiered = calculate_position_risk(
        Direction.LONG,
        100,
        95,
        p,
        exchange_tiers=exchange_tiers,
        contract_value=0.1,
    )
    assert tiered.risk_tier == 2
    assert tiered.maintenance_margin_rate == pytest.approx(0.012)
    assert tiered.risk_tier_source == "okx_public_position_tiers"
    assert (
        estimate_liquidation_price(Direction.SHORT, 100, leverage=2, maintenance_margin_rate=0.005)
        > 100
    )
    from dataclasses import fields

    assert "wallet_balance" not in {field.name for field in fields(TradeSignal)}
    assert generate_signal(candles("up"), data_valid=False).valid is False


def test_position_manager_open_hold_close_and_reverse():
    ts = datetime.now(UTC)
    long = TradeSignal("BTC-USDT-SWAP", "15m", ts, Direction.LONG, 0.8, 100, 95, 110)
    assert manage_position(None, long, current_price=100).action == PositionAction.OPEN_LONG
    pos = PaperPosition(1, "BTC-USDT-SWAP", "15m", Direction.LONG, 1, 100, 95, 110, ts)
    assert manage_position(pos, long, current_price=105).action == PositionAction.HOLD_LONG
    assert manage_position(pos, long, current_price=94).action == PositionAction.CLOSE_LONG
    short = TradeSignal("BTC-USDT-SWAP", "15m", ts, Direction.SHORT, 0.8, 100, 105, 90)
    assert manage_position(pos, short, current_price=101).action == PositionAction.REVERSE_TO_SHORT
    neutral = TradeSignal("BTC-USDT-SWAP", "15m", ts, None, 0.0, 100, None, None)
    assert manage_position(pos, neutral, current_price=94).action == PositionAction.CLOSE_LONG


def test_paper_ledger_persists_trade_and_computes_fees(tmp_path):
    path = tmp_path / "paper.sqlite"
    ledger = PaperLedger(path, RiskParameters(fixed_quote_notional=100))
    opened = ledger.open_position(
        symbol="BTC-USDT-SWAP",
        timeframe="15m",
        direction=Direction.LONG,
        price=100,
        stop_loss=95,
        take_profit=110,
    )
    assert opened.quantity == 1
    closed = ledger.close_position("BTC-USDT-SWAP", exit_price=110)
    assert closed["status"] == "CLOSED" and closed["pnl"] > 0 and closed["fees"] > 0
    assert ledger.summary()["closed_trades"] == 1
    ledger.close()
    ledger2 = PaperLedger(path)
    assert ledger2.history()[0]["status"] == "CLOSED"
    ledger2.close()


def test_backtest_and_walk_forward_use_oos_windows_with_costs():
    rows = candles("up", 180)
    funding = {row.timestamp.isoformat(): 0.0001 for row in rows}
    result = run_backtest(
        rows,
        parameters=RiskParameters(fixed_quote_notional=100),
        funding_rate_by_timestamp=funding,
    )
    assert result.trade_count >= 0 and result.fees >= 0 and result.funding > 0
    wf = run_walk_forward(
        rows,
        train_size=80,
        test_size=40,
        step_size=40,
        funding_rate_by_timestamp=funding,
    )
    assert len(wf.windows) == 2
    assert wf.aggregate.funding > 0
    assert all(w.result.trade_count >= 0 for w in wf.windows)
    assert wf.aggregate.trade_count == sum(w.result.trade_count for w in wf.windows)
    assert all(w.train_end < w.test_start for w in wf.windows)
    assert all(w.selected_atr_multiple in (1.5, 1.8, 2.2) for w in wf.windows)
    assert isinstance(result.sharpe_ratio, float)


def test_walk_forward_rejects_insufficient_history():
    with pytest.raises(ValueError, match="Not enough candles"):
        run_walk_forward(candles(count=60), train_size=55, test_size=10)


def test_paper_engine_executes_close_before_reverse_without_live_orders(tmp_path):
    ts = datetime.now(UTC)
    ledger = PaperLedger(tmp_path / "reverse.sqlite")
    engine = PaperTradingEngine(
        ledger, PersistentKillSwitch(tmp_path / "isolated-kill-switch.json")
    )
    long = TradeSignal("BTC-USDT-SWAP", "15m", ts, Direction.LONG, 0.8, 100, 95, 110)
    opened = engine.process(long, current_price=100)
    assert opened.action == PositionAction.OPEN_LONG
    assert ledger.get_open_position("BTC-USDT-SWAP").direction == Direction.LONG
    short = TradeSignal("BTC-USDT-SWAP", "15m", ts, Direction.SHORT, 0.8, 100, 105, 90)
    reversed_trade = engine.process(short, current_price=101)
    assert reversed_trade.action == PositionAction.REVERSE_TO_SHORT
    assert reversed_trade.closed_trade_id is not None
    assert ledger.get_open_position("BTC-USDT-SWAP").direction == Direction.SHORT
    assert ledger.summary()["closed_trades"] == 1
    ledger.close()


def test_default_walk_forward_fits_with_provider_maximum_candle_batch():
    result = run_walk_forward(candles("up", 300))
    assert result.train_size == 180
    assert result.test_size == 60
    assert len(result.windows) == 2


@pytest.mark.parametrize("bad_price", [float("nan"), float("inf"), 0.0, -1.0])
def test_position_manager_blocks_non_finite_or_non_positive_market_price(bad_price):
    ts = datetime.now(UTC)
    signal = TradeSignal("BTC-USDT-SWAP", "15m", ts, Direction.LONG, 0.8, 100, 95, 110)
    decision = manage_position(None, signal, current_price=bad_price)
    assert decision.action == PositionAction.BLOCKED


def test_position_manager_blocks_malformed_directional_brackets():
    ts = datetime.now(UTC)
    malformed = TradeSignal("BTC-USDT-SWAP", "15m", ts, Direction.LONG, 0.8, 100, 105, 110)
    decision = manage_position(None, malformed, current_price=100)
    assert decision.action == PositionAction.BLOCKED
    assert "bracket" in decision.reason


def test_position_manager_blocks_non_finite_confidence():
    ts = datetime.now(UTC)
    malformed = TradeSignal("BTC-USDT-SWAP", "15m", ts, Direction.SHORT, float("nan"), 100, 105, 90)
    decision = manage_position(None, malformed, current_price=100)
    assert decision.action == PositionAction.BLOCKED


def test_paper_engine_blocks_new_symbol_when_portfolio_correlation_is_unknown(tmp_path):
    ts = datetime.now(UTC)
    ledger = PaperLedger(tmp_path / "portfolio-veto.sqlite")
    engine = PaperTradingEngine(
        ledger, PersistentKillSwitch(tmp_path / "isolated-kill-switch.json")
    )
    btc = TradeSignal("BTC-USDT-SWAP", "15m", ts, Direction.LONG, 0.8, 100, 95, 110)
    eth = TradeSignal("ETH-USDT-SWAP", "15m", ts, Direction.LONG, 0.8, 100, 95, 110)

    assert engine.process(btc, current_price=100).action == PositionAction.OPEN_LONG
    blocked = engine.process(eth, current_price=100)

    assert blocked.action == PositionAction.BLOCKED
    assert "correlation evidence incomplete" in blocked.reason
    assert ledger.get_open_position("BTC-USDT-SWAP") is not None
    assert ledger.get_open_position("ETH-USDT-SWAP") is None
    ledger.close()


def test_paper_engine_blocks_correlated_same_direction_exposure(tmp_path):
    ts = datetime.now(UTC)
    ledger = PaperLedger(tmp_path / "portfolio-correlation.sqlite")
    engine = PaperTradingEngine(
        ledger, PersistentKillSwitch(tmp_path / "isolated-kill-switch.json")
    )
    btc = TradeSignal("BTC-USDT-SWAP", "15m", ts, Direction.LONG, 0.8, 100, 95, 110)
    eth = TradeSignal("ETH-USDT-SWAP", "15m", ts, Direction.LONG, 0.8, 100, 95, 110)
    returns = {
        "BTC-USDT-SWAP": [1, 2, 3, 4, 5],
        "ETH-USDT-SWAP": [2, 4, 6, 8, 10],
    }

    assert engine.process(btc, current_price=100).action == PositionAction.OPEN_LONG
    blocked = engine.process(eth, current_price=100, returns_by_symbol=returns)

    assert blocked.action == PositionAction.BLOCKED
    assert "correlation/concentration limit" in blocked.reason
    assert ledger.get_open_position("ETH-USDT-SWAP") is None
    ledger.close()


def test_paper_engine_allows_second_position_with_uncorrelated_evidence(tmp_path):
    ts = datetime.now(UTC)
    ledger = PaperLedger(tmp_path / "portfolio-diversified.sqlite")
    engine = PaperTradingEngine(
        ledger, PersistentKillSwitch(tmp_path / "isolated-kill-switch.json")
    )
    btc = TradeSignal("BTC-USDT-SWAP", "15m", ts, Direction.LONG, 0.8, 100, 95, 110)
    eth = TradeSignal("ETH-USDT-SWAP", "15m", ts, Direction.SHORT, 0.8, 100, 105, 90)
    returns = {
        "BTC-USDT-SWAP": [1, 2, 3, 4, 5],
        "ETH-USDT-SWAP": [1, -1, 1, -1, 1],
    }

    assert engine.process(btc, current_price=100).action == PositionAction.OPEN_LONG
    opened = engine.process(eth, current_price=100, returns_by_symbol=returns)

    assert opened.action == PositionAction.OPEN_SHORT
    assert ledger.get_open_position("ETH-USDT-SWAP") is not None
    ledger.close()


def test_backtest_applies_off_candle_funding_settlement_events():
    rows = candles("up", 180)
    parameters = RiskParameters(fixed_quote_notional=100)
    baseline = run_backtest(rows, parameters=parameters)
    assert baseline.trades, "fixture should generate at least one trade"
    trade = baseline.trades[0]
    entry = datetime.fromisoformat(trade.entry_time)
    exit_time = datetime.fromisoformat(trade.exit_time)
    event_time = entry + (exit_time - entry) / 2
    # Settlement deliberately does not align to a candle timestamp.
    rates = {event_time.isoformat(): 0.001}
    result = run_backtest(rows, parameters=parameters, funding_rate_by_timestamp=rates)
    funded_trade = next(t for t in result.trades if t.entry_time == trade.entry_time)
    assert funded_trade.funding == pytest.approx(100 * 0.001)
    expected_net = funded_trade.gross_pnl - funded_trade.fees - funded_trade.funding
    assert funded_trade.net_pnl == pytest.approx(expected_net)


def test_backtest_rejects_naive_funding_event_timestamp():
    rows = candles("up", 180)
    with pytest.raises(ValueError, match="timezone-aware"):
        run_backtest(rows, funding_rate_by_timestamp={"2026-01-01T00:00:00": 0.001})


def test_paper_reversal_rolls_back_close_when_new_open_fails(tmp_path):
    ts = datetime.now(UTC)
    ledger = PaperLedger(tmp_path / "atomic-reversal.sqlite")
    engine = PaperTradingEngine(
        ledger, PersistentKillSwitch(tmp_path / "isolated-kill-switch.json")
    )
    long = TradeSignal("BTC-USDT-SWAP", "15m", ts, Direction.LONG, 0.8, 100, 95, 110)
    assert engine.process(long, current_price=100).action == PositionAction.OPEN_LONG
    original = ledger.get_open_position("BTC-USDT-SWAP")
    ledger.db.execute(
        """CREATE TRIGGER reject_reverse_open BEFORE INSERT ON paper_events
           WHEN NEW.event='OPEN' AND NEW.detail LIKE '%reversal%'
           BEGIN SELECT RAISE(ABORT, 'reverse-open failure'); END"""
    )
    short = TradeSignal("BTC-USDT-SWAP", "15m", ts, Direction.SHORT, 0.8, 100, 105, 90)
    with pytest.raises(Exception, match="reverse-open failure"):
        engine.process(short, current_price=101)
    restored = ledger.get_open_position("BTC-USDT-SWAP")
    assert restored is not None
    assert restored.position_id == original.position_id
    assert restored.direction == Direction.LONG
    assert ledger.summary()["closed_trades"] == 0
    assert (
        ledger.db.execute("SELECT COUNT(*) FROM paper_events WHERE event='CLOSE'").fetchone()[0]
        == 0
    )
    ledger.close()


def test_paper_monitor_prioritizes_stop_when_both_bar_extremes_hit(tmp_path):
    now = datetime.now(UTC)
    ledger = PaperLedger(tmp_path / "monitor-stop-priority.sqlite")
    engine = PaperTradingEngine(
        ledger, PersistentKillSwitch(tmp_path / "isolated-kill-switch.json")
    )
    ledger.open_position(
        symbol="BTC-USDT-SWAP",
        timeframe="15m",
        direction=Direction.LONG,
        price=100,
        stop_loss=95,
        take_profit=110,
        timestamp=now - timedelta(hours=1),
    )
    result = engine.monitor_position(
        "BTC-USDT-SWAP",
        mark_price=99,
        mark_fetched_at=now,
        candle_high=111,
        candle_low=94,
        candle_timestamp=now,
    )
    assert result.action == PositionAction.CLOSE_LONG
    assert "stop-loss" in result.reason
    assert result.fill_price == pytest.approx(95 * (1 - ledger.parameters.slippage_rate))
    assert ledger.get_open_position("BTC-USDT-SWAP") is None
    ledger.close()


def test_paper_monitor_short_take_profit_closes_without_reverse(tmp_path):
    now = datetime.now(UTC)
    ledger = PaperLedger(tmp_path / "monitor-short-target.sqlite")
    engine = PaperTradingEngine(
        ledger, PersistentKillSwitch(tmp_path / "isolated-kill-switch.json")
    )
    ledger.open_position(
        symbol="ETH-USDT-SWAP",
        timeframe="15m",
        direction=Direction.SHORT,
        price=100,
        stop_loss=105,
        take_profit=90,
        timestamp=now - timedelta(hours=1),
    )
    result = engine.monitor_position(
        "ETH-USDT-SWAP",
        mark_price=89,
        mark_fetched_at=now,
        candle_high=101,
        candle_low=88,
        candle_timestamp=now,
    )
    assert result.action == PositionAction.CLOSE_SHORT
    assert "take-profit" in result.reason
    assert result.fill_price == pytest.approx(90 * (1 + ledger.parameters.slippage_rate))
    assert ledger.get_open_position("ETH-USDT-SWAP") is None
    ledger.close()


def test_paper_monitor_rejects_stale_mark_and_keeps_position_open(tmp_path):
    now = datetime.now(UTC)
    ledger = PaperLedger(tmp_path / "monitor-stale.sqlite")
    engine = PaperTradingEngine(
        ledger, PersistentKillSwitch(tmp_path / "isolated-kill-switch.json")
    )
    ledger.open_position(
        symbol="BTC-USDT-SWAP",
        timeframe="15m",
        direction=Direction.LONG,
        price=100,
        stop_loss=95,
        take_profit=110,
        timestamp=now - timedelta(hours=1),
    )
    result = engine.monitor_position(
        "BTC-USDT-SWAP",
        mark_price=94,
        mark_fetched_at=now - timedelta(seconds=60),
        candle_high=100,
        candle_low=94,
        candle_timestamp=now,
    )
    assert result.action == PositionAction.BLOCKED
    assert ledger.get_open_position("BTC-USDT-SWAP") is not None
    ledger.close()
