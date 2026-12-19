# ruff: noqa: E501  # CSS rule rows are intentionally one rule per line.
"""Atlas dashboard visual theme.

Presentation only. This module emits CSS and never reads market data, settings,
session state, or any trading / risk component. It is injected once by app.py
through ``inject_theme()`` and is safe to remove by restoring the previous
inline <style> block from the backup folder.
"""

from __future__ import annotations

from atlas.ui._streamlit_compat import st

# System-font stacks only: no external font download (works offline, no
# third-party request from the dashboard). Inter / IBM Plex Mono are used when
# they happen to be installed locally.
FONT_SANS = (
    "Inter, 'Segoe UI Variable Text', 'Segoe UI', system-ui, -apple-system, "
    "'Helvetica Neue', Arial, sans-serif"
)
FONT_MONO = (
    "'IBM Plex Mono', 'Cascadia Mono', 'SF Mono', Consolas, 'Liberation Mono', Menlo, monospace"
)

# Single source of truth for the visual language.
DESIGN_TOKENS: dict[str, str] = {
    # surfaces
    "bg": "#070D17",
    "bg-raised": "#0B1524",
    "surface": "#0F1B2D",
    "surface-2": "#0C1626",
    "line": "#1A2B42",
    "line-strong": "#24425E",
    "control-border": "#5A7592",
    # text
    "text": "#E6EEF8",
    "text-dim": "#A9BDD1",
    "muted": "#7F95AD",
    # accents (restrained)
    "cyan": "#3DDCD0",
    "blue": "#4C9AFF",
    # semantic states
    "long": "#34D399",
    "short": "#F87171",
    "warn": "#F5B454",
    "unknown": "#8294A8",
    # shape
    "radius-sm": "8px",
    "radius-md": "12px",
    "radius-lg": "16px",
    "shadow": "0 10px 30px rgba(0,0,0,.35)",
    # legacy aliases kept so older markup keeps resolving
    "panel": "#0F1B2D",
    "pink": "#F87171",
    "amber": "#F5B454",
    "font-sans": FONT_SANS,
    "font-mono": FONT_MONO,
}


def _root_css() -> str:
    body = ";".join(f"--{name}:{value}" for name, value in DESIGN_TOKENS.items())
    return f":root{{color-scheme:dark;{body}}}"


_FOUNDATION_CSS = """
*,*::before,*::after{box-sizing:border-box}
html,body,[data-testid="stAppViewContainer"]{margin:0;background:radial-gradient(ellipse at 50% 0%,#0F2236 0%,var(--bg) 46%,#04070D 100%);color:var(--text);font-family:var(--font-sans)}
[data-testid="stHeader"],[data-testid="stToolbar"],#MainMenu,footer{visibility:hidden}
.block-container{width:100%;min-width:0;max-width:1600px;padding:1.1rem 2rem 2rem}
*{scrollbar-width:thin;scrollbar-color:var(--line-strong) transparent}
:focus-visible{outline:2px solid var(--cyan);outline-offset:2px}
[data-testid="stMarkdownContainer"]{color:var(--text)}
[data-testid="stMarkdownContainer"] h3,[data-testid="stHeading"] h3{font-size:1.05rem;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--text);margin:1.6rem 0 .6rem;padding-bottom:.5rem;border-bottom:1px solid var(--line)}
[data-testid="stMarkdownContainer"] h4,[data-testid="stHeading"] h4{font-size:.9rem;font-weight:600;letter-spacing:.05em;color:var(--text-dim);margin:1.2rem 0 .4rem}
[data-testid="stCaptionContainer"],.stCaption{color:var(--muted)}
hr{border-color:var(--line)}
[data-testid="stSelectbox"]{max-width:420px}
"""

_NATIVE_WIDGET_CSS = """
[data-testid="stMetric"]{background:linear-gradient(145deg,var(--surface),var(--surface-2));border:1px solid var(--line);border-radius:var(--radius-md);padding:.75rem .9rem;box-shadow:0 2px 12px rgba(0,0,0,.25);transition:border-color .2s ease}
[data-testid="stMetric"]:hover{border-color:var(--line-strong)}
[data-testid="stMetricLabel"],[data-testid="stMetricLabel"] p{color:var(--muted);font-family:var(--font-mono);font-size:.68rem;letter-spacing:.08em;text-transform:uppercase}
[data-testid="stMetricValue"]{color:var(--text);font-size:clamp(1.05rem,1.2vw + .6rem,1.45rem);font-weight:650;font-variant-numeric:tabular-nums}
[data-testid="stMetricValue"]>div{white-space:normal;overflow-wrap:anywhere}
[data-testid="stDataFrame"]{border:1px solid var(--line);border-radius:var(--radius-md);overflow:hidden}
[data-testid="stExpander"]{border:1px solid var(--line);border-radius:var(--radius-md);background:var(--surface-2)}
[data-testid="stExpander"] summary{font-family:var(--font-mono);font-size:.78rem;letter-spacing:.06em;color:var(--text-dim)}
[data-testid="stExpander"] summary:hover{color:var(--text)}
[data-testid="stAlert"]{border-radius:var(--radius-md);border:1px solid var(--line)}
[data-testid="stForm"]{border:1px solid var(--line);border-radius:var(--radius-md);background:var(--surface-2)}
.stButton>button,.stDownloadButton>button,.stFormSubmitButton>button,button[data-testid^="stBaseButton-secondary"]{border-radius:var(--radius-sm);border:1px solid var(--control-border);background:var(--surface);color:var(--text);font-weight:500;transition:border-color .2s ease,background .2s ease}
.stButton>button:hover,.stDownloadButton>button:hover,.stFormSubmitButton>button:hover,button[data-testid^="stBaseButton-secondary"]:hover{border-color:var(--cyan);color:var(--text);background:var(--bg-raised)}
.stButton>button[kind="primary"],.stFormSubmitButton>button[kind="primary"],button[data-testid^="stBaseButton-primary"],button[data-testid^="stBaseButton-primary"]:hover{background:var(--blue);border-color:var(--blue);color:#04101C}
[data-baseweb="select"]>div,[data-baseweb="input"]>div,[data-testid="stNumberInput"] input,[data-baseweb="textarea"]{background:var(--surface);border-color:var(--control-border);border-radius:var(--radius-sm)}
[data-baseweb="popover"] [data-baseweb="menu"]{background:var(--surface);border:1px solid var(--line-strong)}
[data-testid="stWidgetLabel"] p{color:var(--text-dim);font-size:.8rem}
button[data-baseweb="tab"]{font-weight:500;color:var(--muted)}
button[data-baseweb="tab"][aria-selected="true"]{color:var(--text)}
[data-baseweb="tab-highlight"]{background:var(--cyan);height:2px}
[data-baseweb="tab-border"]{background:var(--line)}
"""

_COMPONENT_CSS = """
.topbar{display:flex;justify-content:space-between;min-width:0;max-width:100%;border-bottom:1px solid var(--line);padding:4px 0 15px;margin-bottom:18px}
.brand{font-weight:800;letter-spacing:3px;font-size:20px;color:#EAF6FF}.brand span{color:var(--cyan)}
.subbrand,.topmeta,.tiny,.panel-title,.eyebrow{font-family:var(--font-mono)}
.subbrand{font-size:10px;letter-spacing:2px;color:var(--muted);margin-top:3px}
.topmeta{max-width:100%;font-size:10px;color:var(--text-dim);letter-spacing:1px;text-align:right;overflow-wrap:anywhere}
.panel{background:linear-gradient(145deg,var(--surface),var(--surface-2));border:1px solid var(--line);border-radius:var(--radius-md);padding:15px 16px;box-shadow:var(--shadow)}
.panel-title{font-size:10px;font-weight:600;letter-spacing:1.8px;color:var(--text-dim);text-transform:uppercase;margin-bottom:12px}
.eyebrow{font-size:10px;letter-spacing:1.5px;color:var(--cyan)}
.big{font-size:22px;font-weight:700;color:#F0F8FF;margin:6px 0}
.muted{font-size:11px;color:var(--muted);line-height:1.55}
.tiny{font-size:10px;color:var(--muted);letter-spacing:.6px}
.metric-grid{display:grid;grid-template-columns:1fr 1fr;gap:9px}
.metric{border:1px solid var(--line);border-radius:var(--radius-sm);background:var(--bg-raised);padding:10px}
.metric b{display:block;color:var(--text);font-size:16px;margin:5px 0}.metric small{font:10px var(--font-mono);color:var(--muted);letter-spacing:1px}
.pill{display:inline-block;padding:4px 8px;border:1px solid var(--line-strong);border-radius:20px;color:var(--cyan);font:10px var(--font-mono);letter-spacing:.8px}
.warn{border-color:#795C35;color:var(--warn)}
.divider{height:1px;background:var(--line);margin:12px 0}
.agent-row{display:flex;justify-content:space-between;align-items:center;padding:8px 0;border-bottom:1px solid var(--line);font-size:11px;color:var(--text-dim)}
.agent-row:last-child{border:0}.state{font:10px var(--font-mono);color:var(--warn)}
.bar{height:5px;border-radius:8px;background:var(--line);margin:6px 0 11px;overflow:hidden}.bar i{display:block;height:100%;background:linear-gradient(90deg,#258EAC,var(--cyan));border-radius:8px}
.notice{border:1px solid #765A32;background:#241D15;color:#FFD99A;padding:10px 12px;border-radius:var(--radius-sm);font-size:11px;line-height:1.5}
.stage-head{display:flex;justify-content:space-between;padding:5px 8px 0}.stage-svg{width:100%;height:350px;display:block}
.stage-foot{display:flex;justify-content:space-around;border-top:1px solid var(--line);padding:12px 4px 3px}
.stage-foot b{display:block;text-align:center;font-size:17px;color:#EAFAFF}.stage-foot small{font:10px var(--font-mono);color:var(--muted);letter-spacing:1px}
.footerline{text-align:center;font:10px var(--font-mono);color:var(--muted);letter-spacing:1.4px;padding:17px 0 4px}
.layout-picker{margin-top:8px;color:var(--cyan);font:10px var(--font-mono);letter-spacing:1.7px}
.atlas-nav{display:flex;flex-wrap:wrap;gap:8px;width:100%;min-width:0;margin:10px 0 18px;padding:8px 0;border-bottom:1px solid var(--line)}
.atlas-nav a{display:inline-flex;align-items:center;max-width:100%;padding:7px 11px;border:1px solid var(--line-strong);border-radius:20px;color:var(--text-dim);font:10px var(--font-mono);letter-spacing:.8px;text-decoration:none;background:var(--surface-2)}
.atlas-nav a:hover,.atlas-nav a:focus-visible{color:var(--cyan);border-color:var(--cyan);background:var(--bg-raised)}
.chip-row{display:flex;flex-wrap:wrap;gap:7px;width:100%;min-width:0;margin:10px 0 4px}
.chip{display:inline-flex;flex-wrap:wrap;align-items:center;gap:7px;min-width:0;max-width:100%;min-height:27px;padding:5px 9px;border:1px solid var(--line-strong);border-radius:20px;background:var(--surface-2);color:var(--text-dim);font:10px var(--font-mono);letter-spacing:.35px;overflow-wrap:anywhere}
.chip b{min-width:0;color:var(--text);font-weight:700;overflow-wrap:anywhere}
.chip i{width:6px;height:6px;flex:0 0 6px;border-radius:50%;background:var(--unknown)}
.chip.ok i{background:var(--long)}.chip.warn i{background:var(--warn)}.chip.bad i{background:var(--short)}.chip.unknown i{background:var(--unknown)}.chip.idle i{background:var(--muted)}
.chip.ok{border-color:#28634F}.chip.warn{border-color:#795C35}.chip.bad{border-color:#713D47}
.safety-state.ok,.safety-line b.ok,.agent-row b.ok{color:var(--long)}
.safety-state.warn,.safety-line b.warn,.agent-row b.warn{color:var(--warn)}
.safety-state.bad,.safety-line b.bad,.agent-row b.bad{color:var(--short)}
.safety-state.unknown,.safety-line b.unknown,.agent-row b.unknown{color:var(--muted)}
.hero-panel,.command-card{min-width:0;max-width:100%;background:linear-gradient(135deg,#102B40,#091725);border:1px solid var(--line-strong);border-radius:var(--radius-lg);padding:22px 24px;min-height:145px}
.hero-panel h1{font-size:clamp(25px,3vw,38px);letter-spacing:-1px;margin:8px 0;color:#EFFCFF}
.hero-panel p,.command-card p{color:var(--text-dim);font-size:12px;line-height:1.6;margin:0;overflow-wrap:anywhere}
.hero-tags{display:flex;gap:8px;flex-wrap:wrap;min-width:0;max-width:100%;margin-top:17px}
.hero-tags span{font:10px var(--font-mono);letter-spacing:.8px;color:var(--cyan);border:1px solid var(--line-strong);border-radius:20px;padding:6px 9px}
.safety-state{font-size:20px;font-weight:800;color:var(--long);margin:10px 0}
.safety-line{display:flex;justify-content:space-between;border-top:1px solid var(--line);padding:8px 0;color:var(--text-dim);font-size:10px}
.safety-line b{font:10px var(--font-mono);color:var(--long)}
.terminal-hero{min-height:110px;margin-bottom:14px}
.minimal-hero{min-height:110px;margin-bottom:12px}
"""

_RESPONSIVE_CSS = """
@media(max-width:1100px){.block-container{padding:1rem 1.25rem 2rem}}
@media(max-width:900px){.topbar{flex-wrap:wrap;gap:8px}.topmeta{text-align:left}.atlas-nav{gap:6px}}
@media(max-width:800px){.hero-panel,.command-card{padding:17px;min-height:unset}.hero-panel h1{font-size:25px}}
@media(max-width:640px){.block-container{padding:.75rem .75rem 1.5rem}[data-testid="stMarkdownContainer"] table{display:block;max-width:100%;overflow-x:auto}[data-testid="stMetricValue"]{font-size:1.1rem}[data-testid="stSelectbox"]{max-width:100%}.stage-svg{height:260px}.atlas-nav a{padding:7px 8px;font-size:10px}}
@media(max-width:560px){.stage-foot{flex-wrap:wrap;gap:8px}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
"""


def build_theme_css() -> str:
    """Return the complete dashboard stylesheet (no external requests)."""
    return "\n".join(
        part.strip()
        for part in (
            _root_css(),
            _FOUNDATION_CSS,
            _NATIVE_WIDGET_CSS,
            _COMPONENT_CSS,
            _RESPONSIVE_CSS,
        )
    )


def inject_theme() -> None:
    """Inject the Atlas theme into the current Streamlit page."""
    st.markdown(f"<style>\n{build_theme_css()}\n</style>", unsafe_allow_html=True)
