"""Session-state helpers for fail-closed live futures scan handling."""

from __future__ import annotations

from collections.abc import MutableMapping

LIVE_SCAN_STATE_KEYS = (
    "atlas_last_scan",
    "atlas_live_candles",
    "atlas_last_scan_at",
    "atlas_position_risk",
    "atlas_futures_risk_report",
    "atlas_mark_price_data",
    "atlas_mark_price_error",
    "atlas_tiers_fetched_at",
    "atlas_oi_history_meta",
    "atlas_funding_history",
    "atlas_funding_symbol",
    "atlas_funding_history_error",
    "atlas_sentiment_observation",
    "atlas_sentiment_error",
    "atlas_chief_decision",
    "atlas_chief_intelligence_error",
)


def clear_live_scan_state(state: MutableMapping[str, object]) -> None:
    """Remove every result derived from a previous live snapshot after scan failure.

    The paper ledger, persistent kill switch, user controls and unrelated session
    state are intentionally preserved. A failed refresh must never leave an old
    directional decision or risk approval available to downstream UI components.
    """
    for key in LIVE_SCAN_STATE_KEYS:
        state.pop(key, None)
