from __future__ import annotations

import pytest

from atlas.trading.kill_switch import PersistentKillSwitch
from atlas.ui.paper_trading_panel import paper_entry_gate


def test_kill_switch_defaults_off_and_persists_trip(tmp_path):
    path = tmp_path / "safety" / "kill_switch.json"
    switch = PersistentKillSwitch(path)
    assert not switch.is_tripped()
    state = switch.trip("operator emergency stop")
    assert state.tripped
    assert switch.is_tripped()
    assert PersistentKillSwitch(path).state() == state


def test_kill_switch_reset_requires_explicit_confirmation(tmp_path):
    switch = PersistentKillSwitch(tmp_path / "kill.json")
    switch.trip()
    with pytest.raises(PermissionError):
        switch.reset()
    assert switch.is_tripped()
    state = switch.reset(confirmed=True)
    assert not state.tripped
    assert not switch.is_tripped()


def test_corrupt_kill_switch_state_fails_closed(tmp_path):
    path = tmp_path / "kill.json"
    path.write_text("{broken", encoding="utf-8")
    state = PersistentKillSwitch(path).state()
    assert state.tripped
    assert "unreadable" in state.reason.lower()


def test_paper_entry_gate_blocks_before_market_validation_when_tripped(tmp_path):
    switch = PersistentKillSwitch(tmp_path / "kill.json")
    switch.trip("risk emergency")
    allowed, reason = paper_entry_gate(None, None, None, kill_switch=switch)
    assert not allowed
    assert "kill switch" in reason.lower()
