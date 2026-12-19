"""Optional Streamlit boundary for headless imports and unit tests.

Core UI payloads, validation helpers and safety gates remain importable when
Streamlit is not installed. Actual rendering fails explicitly instead of
silently pretending that a dashboard was displayed.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any


class _UnavailableStreamlit:
    """Small fail-fast proxy; deliberately does not emulate Streamlit widgets."""

    @staticmethod
    def cache_data(*, ttl: int | None = None, show_spinner: bool = True, **_: Any):
        """Keep pure cached functions callable in headless environments."""
        def decorate(function: Callable[..., Any]) -> Callable[..., Any]:
            return function
        return decorate

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)

        def unavailable(*_: Any, **__: Any) -> Any:
            raise RuntimeError(
                f"Streamlit is required for UI rendering ({name}); "
                "headless helpers and tests do not require it."
            )
        return unavailable


try:
    import streamlit as st  # type: ignore[import-not-found]
except ModuleNotFoundError as exc:
    if exc.name != "streamlit":
        raise
    st = _UnavailableStreamlit()


def streamlit_available() -> bool:
    """Return whether the real Streamlit runtime is installed."""
    return not isinstance(st, _UnavailableStreamlit)
