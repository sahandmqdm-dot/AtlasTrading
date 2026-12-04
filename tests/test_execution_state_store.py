from __future__ import annotations

import sqlite3

import pytest

from atlas.execution_state_store import RESET_PHRASE, SQLiteExecutionStateStore


def test_default_is_paper_and_live_request_never_arms(tmp_path):
    store = SQLiteExecutionStateStore(tmp_path / "state.sqlite3")
    initial = store.snapshot()
    assert initial.mode == "PAPER"
    assert not initial.live_requested
    assert not initial.kill_switch_latched
    requested = store.request_live(actor="local-dashboard")
    assert requested.mode == "PAPER"
    assert requested.live_requested
    assert not requested.kill_switch_latched


def test_state_survives_store_recreation(tmp_path):
    path = tmp_path / "state.sqlite3"
    SQLiteExecutionStateStore(path).request_live(actor="operator")
    reopened = SQLiteExecutionStateStore(path)
    assert reopened.snapshot().mode == "PAPER"
    assert reopened.snapshot().live_requested


def test_emergency_stop_is_persistent_and_reset_is_paper_only(tmp_path):
    path = tmp_path / "state.sqlite3"
    store = SQLiteExecutionStateStore(path)
    store.request_live(actor="operator")
    halted = store.emergency_stop(actor="operator", reason="manual stop")
    assert halted.mode == "HALTED"
    assert halted.kill_switch_latched
    assert not halted.live_requested
    reopened = SQLiteExecutionStateStore(path)
    with pytest.raises(RuntimeError, match="exact"):
        reopened.reset_kill_switch(actor="operator", confirmation="reset")
    reset = reopened.reset_kill_switch(actor="operator", confirmation=RESET_PHRASE)
    assert reset.mode == "PAPER"
    assert not reset.kill_switch_latched
    assert not reset.live_requested


def test_live_request_rejected_while_kill_switch_latched(tmp_path):
    store = SQLiteExecutionStateStore(tmp_path / "state.sqlite3")
    store.emergency_stop(actor="operator", reason="test")
    with pytest.raises(RuntimeError, match="latched"):
        store.request_live(actor="operator")


def test_disarm_cannot_clear_a_concurrent_kill_switch(tmp_path):
    store = SQLiteExecutionStateStore(tmp_path / "state.sqlite3")
    store.emergency_stop(actor="operator", reason="test")
    state = store.disarm(actor="operator")
    assert state.mode == "HALTED"
    assert state.kill_switch_latched


def test_audit_is_append_only_and_records_transitions(tmp_path):
    path = tmp_path / "state.sqlite3"
    store = SQLiteExecutionStateStore(path)
    store.request_live(actor="operator")
    store.disarm(actor="operator")
    events = store.audit_events()
    assert [event["action"] for event in reversed(events)] == ["LIVE_REQUESTED", "DISARMED"]
    assert events[0]["actor"] == "operator"
    with sqlite3.connect(path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("DELETE FROM execution_audit")
