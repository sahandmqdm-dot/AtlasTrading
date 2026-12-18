"""Guards for the read-only dashboard status helpers (no hard-coded health)."""

from __future__ import annotations

from pathlib import Path

import pytest

from atlas.ui.status import (
    SCAN_STALE_AFTER_SECONDS,
    Status,
    api_status,
    auto_analysis_status,
    build_status,
    chips_html,
    collect_status,
    data_status,
    execution_status,
    hero_tags_html,
    mode_status,
    panel_html,
    provider_status,
    safety_card_html,
)


def _snapshot(**overrides):
    inputs = {
        "dry_run": True,
        "live_enabled": False,
        "provider": "okx",
        "version": "0.1.0",
        "api_health": {"status": "ok"},
        "api_safety": {"live_trading_enabled": False},
        "has_scan": True,
        "scan_error": None,
        "quality_allowed": True,
        "scan_age_seconds": 12.0,
    }
    inputs.update(overrides)
    return collect_status(**inputs)


def test_execution_is_green_only_when_both_flags_are_confirmed_false() -> None:
    assert execution_status(False, False).value == "LOCKED"
    local_only = execution_status(False, None)
    assert local_only.value == "LOCAL LOCKED | API UNKNOWN" and local_only.state == "warn"
    api_only = execution_status(None, False)
    assert api_only.value == "API LOCKED | LOCAL UNKNOWN" and api_only.state == "warn"
    assert execution_status(None, None).state == "unknown"


@pytest.mark.parametrize(("local", "api"), [(True, False), (False, True), (True, True)])
def test_any_enabled_live_flag_is_unsafe(local: bool, api: bool) -> None:
    result = execution_status(local, api)
    assert (result.value, result.state) == ("UNSAFE", "bad")


def test_mode_reflects_dry_run_setting() -> None:
    assert mode_status(True).value == "DRY-RUN"
    assert mode_status(False).state == "bad"
    assert mode_status(None).value == "UNKNOWN"


def test_unreachable_shared_api_is_degraded_not_healthy() -> None:
    result = api_status(None)
    assert (result.value, result.state) == ("DEGRADED", "warn")
    assert api_status({}).value == "UNKNOWN"
    assert api_status({"status": "ok"}).value == "ONLINE"
    assert api_status({"status": "starting"}).state == "warn"


def test_data_status_covers_every_state_without_inventing_health() -> None:
    kw = {"stale_after_seconds": SCAN_STALE_AFTER_SECONDS}
    assert (
        data_status(
            has_scan=False, error=None, quality_allowed=None, scan_age_seconds=None, **kw
        ).value
        == "NO SCAN"
    )
    assert (
        data_status(
            has_scan=False, error="boom", quality_allowed=None, scan_age_seconds=None, **kw
        ).state
        == "bad"
    )
    assert (
        data_status(has_scan=True, error=None, quality_allowed=None, scan_age_seconds=1, **kw).value
        == "UNKNOWN"
    )
    assert (
        data_status(
            has_scan=True, error=None, quality_allowed=False, scan_age_seconds=1, **kw
        ).value
        == "BLOCKED"
    )
    unknown_age = data_status(
        has_scan=True, error=None, quality_allowed=True, scan_age_seconds=None, **kw
    )
    assert unknown_age.state == "unknown"
    stale = data_status(
        has_scan=True,
        error=None,
        quality_allowed=True,
        scan_age_seconds=SCAN_STALE_AFTER_SECONDS + 1,
        **kw,
    )
    assert stale.value.startswith("STALE") and stale.state == "warn"
    fresh = data_status(has_scan=True, error=None, quality_allowed=True, scan_age_seconds=5, **kw)
    assert fresh.value == "PASS | 5s" and fresh.state == "ok"


def test_scan_error_text_is_never_echoed() -> None:
    result = data_status(
        has_scan=False, error="secret-token-123", quality_allowed=None, scan_age_seconds=None
    )
    assert "secret" not in result.value.lower() + result.hint.lower()


def test_missing_inputs_never_produce_ok_states() -> None:
    snapshot = collect_status(
        dry_run=None,
        live_enabled=None,
        provider=None,
        version=None,
        api_health=None,
        api_safety=None,
        has_scan=False,
        scan_error=None,
        quality_allowed=None,
        scan_age_seconds=None,
    )
    assert all(item.state != "ok" for item in snapshot.chips())


def test_provider_build_and_auto_analysis_are_derived_from_inputs() -> None:
    assert provider_status("okx").value == "OKX"
    assert provider_status("configured:okx").value == "CONFIGURED: OKX"
    assert provider_status("").state == "unknown"
    assert build_status("0.1.0").value == "v0.1.0"
    assert build_status(None).value == "UNKNOWN"
    assert auto_analysis_status(True, 30).value == "ON | 30s"
    assert auto_analysis_status(False, 30).state == "idle"


def test_html_is_escaped_and_has_no_blank_lines() -> None:
    hostile = Status("X<script>", '"><img src=x onerror=1>', "ok", '"hint"')
    html = chips_html([hostile])
    assert "<script>" not in html and "<img" not in html
    assert "\n\n" not in html and "$" not in html
    assert 'class="chip ok"' in html
    unknown_state = chips_html([Status("A", "B", "not-a-state")])
    assert 'class="chip unknown"' in unknown_state


def test_safety_card_headline_follows_real_execution_state() -> None:
    locked = safety_card_html(_snapshot())
    assert "EXECUTION LOCKED" in locked and "PROTECTED" not in locked
    unsafe = safety_card_html(_snapshot(live_enabled=True))
    assert "EXECUTION UNSAFE" in unsafe and "NOT SAFE" in unsafe
    unknown = safety_card_html(_snapshot(live_enabled=None))
    assert "EXECUTION API LOCKED | LOCAL UNKNOWN" in unknown and "safety-state warn" in unknown
    assert "EXCLUDED" not in locked and "NOT READ" not in locked


def test_hero_tags_and_panels_use_real_values() -> None:
    tags = hero_tags_html(_snapshot())
    assert "FEED: OKX" in tags and "DRY-RUN ONLY" in tags and "LIVE RESEARCH" not in tags
    assert "FEED UNKNOWN" in hero_tags_html(_snapshot(provider=None))
    snap = _snapshot(dry_run=False)
    panel = panel_html("SYSTEM STATUS", [("Execution mode", snap.mode)], headline=snap.execution)
    assert "NOT DRY-RUN" in panel and 'class="bad"' in panel


def test_app_source_has_no_hardcoded_status_text() -> None:
    source = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
    for banned in (
        "BUILD 0.1.0",
        "ATLAS PROTECTED",
        '<div class="safety-state">PROTECTED</div>',
        '<span class="live-pulse">',
        "<b>EXCLUDED</b>",
        "<b>NOT READ</b>",
        "<b>DEVELOPMENT</b>",
        '"Execution", "LOCKED"',
    ):
        assert banned not in source, banned
