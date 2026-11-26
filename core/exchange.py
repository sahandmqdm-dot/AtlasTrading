"""Fail-closed exchange execution boundary.

This module intentionally has no exchange client and no live-order implementation.
"""

DRY_RUN = True
LIVE_TRADING_ENABLED = False


def place_order(*_args: object, **_kwargs: object) -> None:
    """Reject every order request; paper simulation is implemented separately."""
    raise RuntimeError("Live order placement is disabled; Atlas is research/paper-only.")
