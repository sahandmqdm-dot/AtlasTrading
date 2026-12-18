from atlas.ui.live_scan_state import LIVE_SCAN_STATE_KEYS, clear_live_scan_state


def test_failed_scan_clears_all_snapshot_dependent_state_and_preserves_controls():
    state = {key: object() for key in LIVE_SCAN_STATE_KEYS}
    state.update(
        {
            "atlas_last_scan_error": "exchange unavailable",
            "atlas_auto_analysis": True,
            "atlas_paper_ledger": object(),
            "atlas_kill_switch": object(),
            "unrelated_user_preference": "compact",
        }
    )

    clear_live_scan_state(state)

    assert all(key not in state for key in LIVE_SCAN_STATE_KEYS)
    assert state["atlas_last_scan_error"] == "exchange unavailable"
    assert state["atlas_auto_analysis"] is True
    assert "atlas_paper_ledger" in state
    assert "atlas_kill_switch" in state
    assert state["unrelated_user_preference"] == "compact"


def test_failed_scan_cleanup_is_idempotent():
    state = {"atlas_last_scan": object()}
    clear_live_scan_state(state)
    clear_live_scan_state(state)
    assert state == {}
