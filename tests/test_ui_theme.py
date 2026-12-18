"""Guards for the presentation-only dashboard theme."""

from __future__ import annotations

import re

from atlas.ui.theme import DESIGN_TOKENS, build_theme_css

# Class names emitted by app.py / UI modules; the theme must keep styling them.
LEGACY_CLASSES = [
    ".topbar",
    ".brand",
    ".subbrand",
    ".topmeta",
    ".panel",
    ".panel-title",
    ".eyebrow",
    ".agent-row",
    ".hero-panel",
    ".command-card",
    ".hero-tags",
    ".safety-state",
    ".safety-line",
    ".terminal-hero",
    ".minimal-hero",
    ".layout-picker",
    ".footerline",
]


def test_theme_has_no_external_requests() -> None:
    css = build_theme_css().lower()
    assert "@import" not in css
    assert "http://" not in css and "https://" not in css
    assert "googleapis" not in css and "url(" not in css


def test_theme_is_safe_for_markdown_injection() -> None:
    css = build_theme_css()
    assert "$" not in css  # Streamlit markdown could treat pairs as LaTeX
    assert "<script" not in css.lower() and "</style" not in css.lower()
    assert "\n\n" not in css  # blank lines can end an HTML block early


def test_theme_braces_are_balanced() -> None:
    css = build_theme_css()
    assert css.count("{") == css.count("}")


def test_theme_keeps_legacy_component_selectors() -> None:
    css = build_theme_css()
    missing = [name for name in LEGACY_CLASSES if name not in css]
    assert missing == []


def test_theme_supports_reduced_motion_and_responsive_layouts() -> None:
    css = build_theme_css()
    assert "prefers-reduced-motion:reduce" in css
    assert "animation:none!important" in css
    assert "max-width:640px" in css and "max-width:900px" in css


def test_theme_has_no_unused_live_or_agent_activity_animation() -> None:
    css = build_theme_css()
    for misleading in ("live-pill", "live-pulse", "agent-tile", "atlasPulse", "atlasSweep"):
        assert misleading not in css


def test_theme_styles_native_streamlit_widgets() -> None:
    css = build_theme_css()
    assert "box-sizing:border-box" in css
    for selector in ("stMetric", "stDataFrame", "stExpander", "stAlert", "stForm"):
        assert f'data-testid="{selector}"' in css


def test_every_css_variable_used_is_defined() -> None:
    css = build_theme_css()
    used = set(re.findall(r"var\(--([a-z0-9-]+)\)", css))
    assert used - set(DESIGN_TOKENS) == set()


def test_semantic_colors_are_distinct() -> None:
    long_, short, warn, unknown = (
        DESIGN_TOKENS[key] for key in ("long", "short", "warn", "unknown")
    )
    assert len({long_, short, warn, unknown}) == 4


TEXT_TOKENS = (
    "text",
    "text-dim",
    "muted",
    "unknown",
    "cyan",
    "blue",
    "long",
    "short",
    "warn",
)


def _luminance(hex_color: str) -> float:
    value = hex_color.lstrip("#")
    channels = [int(value[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(foreground: str, background: str) -> float:
    lighter, darker = sorted((_luminance(foreground), _luminance(background)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def test_text_and_state_tokens_meet_wcag_aa_on_surfaces() -> None:
    for surface in ("bg", "bg-raised", "surface", "surface-2"):
        for name in TEXT_TOKENS:
            ratio = _contrast(DESIGN_TOKENS[name], DESIGN_TOKENS[surface])
            assert ratio >= 4.5, f"{name} on {surface} is {ratio:.2f}:1"


def test_control_border_meets_non_text_contrast() -> None:
    for surface in ("bg", "bg-raised", "surface", "surface-2"):
        ratio = _contrast(DESIGN_TOKENS["control-border"], DESIGN_TOKENS[surface])
        assert ratio >= 3.0, f"control-border on {surface} is {ratio:.2f}:1"


def test_theme_has_no_microscopic_fonts() -> None:
    sizes = [int(size) for size in re.findall(r"font(?:-size)?:(\d+)px", build_theme_css())]
    assert sizes and min(sizes) >= 10


def test_native_buttons_target_current_streamlit_testids() -> None:
    css = build_theme_css()
    assert 'button[data-testid^="stBaseButton-secondary"]' in css
    assert 'button[data-testid^="stBaseButton-primary"]' in css
