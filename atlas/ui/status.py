"""Read-only status chips and panels for the Atlas dashboard (presentation only).

Every value is derived from a real input passed in by the caller. When an input is
missing the state is UNKNOWN / DEGRADED / STALE - never a placeholder "healthy".
No trading, risk, database, network or Streamlit code lives here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from html import escape

# A completed scan older than this is shown as STALE (no new data was pulled).
SCAN_STALE_AFTER_SECONDS = 300

_STATES = frozenset({"ok", "warn", "bad", "unknown", "idle"})
_ONLINE_WORDS = frozenset({"ok", "online", "healthy", "up", "ready"})


@dataclass(frozen=True)
class Status:
    """One labelled, read-only state. ``state`` drives colour, never the text."""

    label: str
    value: str
    state: str  # ok | warn | bad | unknown | idle
    hint: str = ""


@dataclass(frozen=True)
class StatusSnapshot:
    execution: Status
    mode: Status
    api: Status
    data: Status
    provider: Status
    build: Status

    def chips(self) -> list[Status]:
        return [self.execution, self.mode, self.api, self.data, self.provider, self.build]


def execution_status(local_live: bool | None, api_live: bool | None) -> Status:
    """Fail closed unless both local and shared-API live flags are confirmed false."""
    if local_live is True or api_live is True:
        return Status("EXECUTION", "UNSAFE", "bad", "A live-trading flag is enabled")
    if local_live is False and api_live is False:
        return Status(
            "EXECUTION", "LOCKED", "ok", "Local config and shared API confirm live trading disabled"
        )
    if local_live is False and api_live is None:
        return Status(
            "EXECUTION",
            "LOCAL LOCKED | API UNKNOWN",
            "warn",
            "Local live flag is disabled; shared-API safety state is unconfirmed",
        )
    if local_live is None and api_live is False:
        return Status(
            "EXECUTION",
            "API LOCKED | LOCAL UNKNOWN",
            "warn",
            "Shared API reports live trading disabled; local safety flag is unconfirmed",
        )
    return Status(
        "EXECUTION",
        "UNKNOWN",
        "unknown",
        "Local and shared-API safety flags are unconfirmed",
    )


def mode_status(dry_run: bool | None) -> Status:
    if dry_run is True:
        return Status("MODE", "DRY-RUN", "ok", "DRY_RUN is enabled")
    if dry_run is False:
        return Status("MODE", "NOT DRY-RUN", "bad", "DRY_RUN is disabled")
    return Status("MODE", "UNKNOWN", "unknown", "DRY_RUN could not be read")


def api_status(health: Mapping[str, object] | None) -> Status:
    """``health`` is the shared-API health payload, or None when it was unreachable."""
    if health is None:
        return Status(
            "SHARED API", "DEGRADED", "warn", "Shared API unreachable; local research continues"
        )
    raw = health.get("status") if isinstance(health, Mapping) else None
    text = str(raw).strip().upper() if raw is not None else ""
    if not text:
        return Status("SHARED API", "UNKNOWN", "unknown", "Health payload has no status")
    if text.lower() in _ONLINE_WORDS:
        return Status("SHARED API", "ONLINE", "ok", "Shared API answered its health check")
    return Status("SHARED API", text, "warn", "Shared API reports a non-ready status")


def data_status(
    *,
    has_scan: bool,
    error: object | None,
    quality_allowed: bool | None,
    scan_age_seconds: float | None,
    stale_after_seconds: float = SCAN_STALE_AFTER_SECONDS,
) -> Status:
    """State of the last research scan; the error text itself is never echoed."""
    if error:
        return Status("DATA", "ERROR", "bad", "The last scan failed")
    if not has_scan:
        return Status("DATA", "NO SCAN", "idle", "No scan has completed in this session")
    if quality_allowed is None:
        return Status("DATA", "UNKNOWN", "unknown", "Data-quality gate state is unavailable")
    if quality_allowed is False:
        return Status("DATA", "BLOCKED", "warn", "The data-quality gate blocked the last scan")
    if scan_age_seconds is None:
        return Status("DATA", "PASS | AGE UNKNOWN", "unknown", "Scan age could not be determined")
    age = max(0, int(scan_age_seconds))
    if age > stale_after_seconds:
        return Status("DATA", f"STALE | {age}s", "warn", "The last scan is older than the limit")
    return Status("DATA", f"PASS | {age}s", "ok", "Data-quality gate passed; scan age shown")


def provider_status(provider: str | None) -> Status:
    text = (provider or "").strip()
    if not text:
        return Status("FEED", "UNKNOWN", "unknown", "Market-data provider is not configured")
    if text.lower().startswith("configured:"):
        name = text.split(":", 1)[1].strip().upper()
        value = f"CONFIGURED: {name}" if name else "UNKNOWN"
        return Status(
            "FEED", value, "idle", "Provider is configured; no successful scan is recorded"
        )
    return Status(
        "FEED", text.upper(), "idle", "Provider identifier from the latest successful scan"
    )


def build_status(version: str | None) -> Status:
    text = (version or "").strip()
    if not text:
        return Status("BUILD", "UNKNOWN", "unknown", "Package version could not be read")
    return Status("BUILD", f"v{text}", "idle", "Installed package version")


def auto_analysis_status(enabled: bool, refresh_seconds: int) -> Status:
    if enabled:
        return Status(
            "AUTO ANALYSIS", f"ON | {int(refresh_seconds)}s", "ok", "Continuous analysis is enabled"
        )
    return Status("AUTO ANALYSIS", "OFF", "idle", "Scans run only when requested")


def collect_status(
    *,
    dry_run: bool | None,
    live_enabled: bool | None,
    provider: str | None,
    version: str | None,
    api_health: Mapping[str, object] | None,
    api_safety: Mapping[str, object] | None,
    has_scan: bool,
    scan_error: object | None,
    quality_allowed: bool | None,
    scan_age_seconds: float | None,
) -> StatusSnapshot:
    api_live = api_safety.get("live_trading_enabled") if api_safety is not None else None
    return StatusSnapshot(
        execution=execution_status(live_enabled, api_live if isinstance(api_live, bool) else None),
        mode=mode_status(dry_run),
        api=api_status(api_health),
        data=data_status(
            has_scan=has_scan,
            error=scan_error,
            quality_allowed=quality_allowed,
            scan_age_seconds=scan_age_seconds,
        ),
        provider=provider_status(provider),
        build=build_status(version),
    )


def _state(value: str) -> str:
    return value if value in _STATES else "unknown"


def chip_html(status: Status) -> str:
    hint = escape(status.hint, quote=True)
    return (
        f'<span class="chip {_state(status.state)}" title="{hint}"><i></i>'
        f"{escape(status.label)} <b>{escape(status.value)}</b></span>"
    )


def chips_html(items: Sequence[Status]) -> str:
    inner = "".join(chip_html(item) for item in items)
    return f'<div class="chip-row" role="group" aria-label="System status">{inner}</div>'


def hero_tags_html(snapshot: StatusSnapshot, specialists: int = 15) -> str:
    feed = snapshot.provider
    feed_text = f"FEED: {feed.value}" if feed.state != "unknown" else "FEED UNKNOWN"
    mode_text = "DRY-RUN ONLY" if snapshot.mode.value == "DRY-RUN" else snapshot.mode.value
    tags = (f"{int(specialists)} SPECIALISTS", feed_text, mode_text)
    return "".join(f"<span>{escape(tag)}</span>" for tag in tags)


def safety_card_html(snapshot: StatusSnapshot) -> str:
    execution = snapshot.execution
    headline = f"EXECUTION {execution.value}"
    if execution.state == "ok":
        note = (
            "Live execution is disabled by configuration. "
            "This workspace is research and paper-simulation only."
        )
    else:
        note = "Execution state is not verified. Treat live execution as NOT SAFE until it is."
    rows = (
        ("Live execution", execution),
        ("Execution mode", snapshot.mode),
        ("Shared API", snapshot.api),
        ("Data gate", snapshot.data),
        ("Market feed", snapshot.provider),
    )
    lines = "".join(
        f'<div class="safety-line"><span>{escape(label)}</span>'
        f'<b class="{_state(item.state)}">{escape(item.value)}</b></div>'
        for label, item in rows
    )
    return (
        '<div class="command-card"><div class="panel-title">EXECUTION SAFETY</div>'
        f'<div class="safety-state {_state(execution.state)}">{escape(headline)}</div>'
        f"<p>{escape(note)}</p>{lines}</div>"
    )


def panel_html(
    title: str, rows: Sequence[tuple[str, Status]], headline: Status | None = None
) -> str:
    head = ""
    if headline is not None:
        head = (
            f'<div class="safety-state {_state(headline.state)}">'
            f"{escape(headline.label)} {escape(headline.value)}</div>"
        )
    lines = "".join(
        f'<div class="agent-row"><span>{escape(label)}</span>'
        f'<b class="{_state(item.state)}">{escape(item.value)}</b></div>'
        for label, item in rows
    )
    return f'<div class="panel"><div class="panel-title">{escape(title)}</div>{head}{lines}</div>'
