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


def test_legacy_json_kill_switch_state_is_migrated(tmp_path):
    import json

    legacy = tmp_path / "kill_switch.json"
    database = tmp_path / "kill_switch.sqlite3"
    legacy.write_text(
        json.dumps({
            "tripped": True,
            "reason": "legacy emergency",
            "changed_at": "2026-12-02T10:00:00+00:00",
        }),
        encoding="utf-8",
    )
    state = PersistentKillSwitch(database).state()
    assert state.tripped
    assert state.reason == "legacy emergency"
    assert database.exists()


def test_entry_guard_serializes_entry_with_emergency_stop(tmp_path):
    import threading
    import time

    switch = PersistentKillSwitch(tmp_path / "atomic-kill.sqlite3")
    stop_finished = threading.Event()
    stop_errors = []

    def trip_from_another_thread():
        try:
            # A second object instance exercises the shared lock-file protocol.
            PersistentKillSwitch(switch.path).trip("concurrent emergency stop")
        except Exception as exc:  # surfaced below; test must not hide worker failures
            stop_errors.append(exc)
        finally:
            stop_finished.set()

    with switch.entry_guard() as state:
        assert not state.tripped
        worker = threading.Thread(target=trip_from_another_thread, daemon=True)
        worker.start()
        time.sleep(0.15)
        # Emergency stop cannot commit while the entry authorization lock is held.
        assert not stop_finished.is_set()

    worker.join(timeout=3)
    assert stop_finished.is_set()
    assert not stop_errors
    assert switch.is_tripped()
