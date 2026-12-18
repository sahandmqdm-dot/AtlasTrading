from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from atlas.trading.futures_risk import FuturesRiskReport
from atlas.trading.kill_switch import PersistentKillSwitch
from atlas.trading.models import Direction
from atlas.ui.paper_trading_panel import paper_entry_gate


def build_gate_inputs(now=None):
    timestamp = now or datetime.now(UTC)
    scan = SimpleNamespace(
        symbol="BTC-USDT-SWAP",
        timeframe="15m",
        data_quality=SimpleNamespace(allowed=True),
        directional_signal=SimpleNamespace(
            direction=Direction.LONG, entry_price=100.0, stop_loss=98.0, take_profit=104.0
        ),
        final_decision=SimpleNamespace(status="DECIDED", side="LONG"),
    )
    mark = {
        "symbol": "BTC-USDT-SWAP",
        "mark_price": 100.0,
        "timestamp": timestamp.isoformat(),
        "source": "okx",
    }
    report = FuturesRiskReport(
        True,
        "NORMAL",
        "BTC-USDT-SWAP",
        100.0,
        0.0,
        100.0,
        100.0,
        0.005,
        "okx_public_position_tiers",
        ("safe",),
        Direction.LONG,
        "okx",
        timestamp,
        30,
        timestamp,
        900,
    )
    chief = SimpleNamespace(
        status="PAPER_CANDIDATE",
        direction="LONG",
        symbol="BTC-USDT-SWAP",
        timeframe="15m",
        entry=100.0,
        stop_loss=98.0,
        take_profit=104.0,
        expires_at=timestamp + timedelta(minutes=15),
    )
    return scan, report, mark, chief


def test_paper_entry_gate_accepts_matching_fresh_risk_evidence(tmp_path):
    scan, report, mark, chief = build_gate_inputs()
    allowed, reason = paper_entry_gate(
        scan,
        report,
        mark,
        chief_decision=chief,
        kill_switch=PersistentKillSwitch(tmp_path / "isolated-kill-switch.json"),
    )
    assert allowed
    assert reason == "Paper entry gates passed"


def test_paper_entry_gate_rejects_adjudicator_direction_mismatch(tmp_path):
    scan, report, mark, chief = build_gate_inputs()
    scan.final_decision.side = "SHORT"
    allowed, reason = paper_entry_gate(
        scan,
        report,
        mark,
        chief_decision=chief,
        kill_switch=PersistentKillSwitch(tmp_path / "isolated-kill-switch.json"),
    )
    assert not allowed
    assert "adjudicator" in reason.lower()


def test_paper_entry_gate_rejects_stale_mark(tmp_path):
    scan, report, mark, chief = build_gate_inputs(datetime.now(UTC) - timedelta(seconds=60))
    allowed, reason = paper_entry_gate(
        scan,
        report,
        mark,
        chief_decision=chief,
        kill_switch=PersistentKillSwitch(tmp_path / "isolated-kill-switch.json"),
    )
    assert not allowed
    assert "stale" in reason.lower()


def test_paper_entry_gate_rejects_missing_chief_intelligence_decision(tmp_path):
    scan, report, mark, _ = build_gate_inputs()
    allowed, reason = paper_entry_gate(
        scan,
        report,
        mark,
        kill_switch=PersistentKillSwitch(tmp_path / "isolated-kill-switch.json"),
    )
    assert not allowed
    assert "Chief Intelligence" in reason


def test_paper_entry_gate_rejects_chief_direction_mismatch(tmp_path):
    scan, report, mark, chief = build_gate_inputs()
    chief.direction = "SHORT"
    allowed, reason = paper_entry_gate(
        scan,
        report,
        mark,
        chief_decision=chief,
        kill_switch=PersistentKillSwitch(tmp_path / "isolated-kill-switch.json"),
    )
    assert not allowed
    assert "Chief Intelligence" in reason


def test_paper_entry_gate_rejects_expired_chief_decision(tmp_path):
    scan, report, mark, chief = build_gate_inputs()
    chief.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    allowed, reason = paper_entry_gate(
        scan,
        report,
        mark,
        chief_decision=chief,
        kill_switch=PersistentKillSwitch(tmp_path / "isolated-kill-switch.json"),
    )
    assert not allowed
    assert "expired" in reason.lower()


def test_paper_entry_gate_rejects_chief_price_level_mismatch(tmp_path):
    scan, report, mark, chief = build_gate_inputs()
    chief.stop_loss = 97.0
    allowed, reason = paper_entry_gate(
        scan,
        report,
        mark,
        chief_decision=chief,
        kill_switch=PersistentKillSwitch(tmp_path / "isolated-kill-switch.json"),
    )
    assert not allowed
    assert "levels" in reason.lower()
