"""Operational 3D neural command center rendered from actual specialist telemetry."""

from __future__ import annotations

from html import escape
from math import cos, pi, sin
from typing import Any

ROSTER = [
    ("market_regime", "REGIME"),
    ("trend_analysis", "TREND"),
    ("technical_analysis", "TECH"),
    ("price_action", "PRICE"),
    ("market_structure", "STRUCT"),
    ("support_resistance", "LEVELS"),
    ("volume_analysis", "VOLUME"),
    ("order_flow", "FLOW"),
    ("open_interest", "OI"),
    ("funding_rate", "FUNDING"),
    ("liquidation_analysis", "LIQUID"),
    ("volatility", "VOL"),
    ("sentiment", "SENT"),
    ("risk_management", "RISK"),
    ("portfolio_manager", "PORT"),
]

COLORS = {
    "LONG": "#43e6b1",
    "SHORT": "#ff789d",
    "HOLD": "#ffc66d",
    "VETO": "#ffb454",
    "WAIT": "#607b91",
}


def render_neural_map(scan: Any | None, error: str | None = None) -> str:
    """Render 15 specialists around a 3D core; active channels require real results."""
    results = {item.agent: item for item in scan.agent_results} if scan else {}
    counts = {key: 0 for key in COLORS}
    links: list[str] = []
    nodes: list[str] = []
    cx, cy, radius = 360, 225, 158

    for index, (key, label) in enumerate(ROSTER):
        angle = -pi / 2 + 2 * pi * index / len(ROSTER)
        x = cx + radius * cos(angle)
        y = cy + radius * sin(angle)
        result = results.get(key)
        if result is None:
            state, score, reason = "WAIT", 0.0, "No specialist result in the latest scan."
        else:
            state = "VETO" if result.veto else result.side.value
            if state not in COLORS:
                state = "WAIT"
            score = float(result.score)
            reason = "; ".join(result.reasons) or "No reason supplied."
        counts[state] += 1
        color = COLORS[state]
        mid_x, mid_y = (x + cx) / 2, (y + cy) / 2
        bend = 15 if index % 2 == 0 else -15
        control_x = mid_x + (cy - y) / radius * bend
        control_y = mid_y + (x - cx) / radius * bend
        path_id = f"atlas-route-{index}"
        links.append(
            f'<path id="{path_id}" class="{"active-route" if result else "idle-route"}" '
            f'd="{x:.1f},{y:.1f} Q {control_x:.1f},{control_y:.1f} {cx},{cy}" '
            f'fill="none" stroke="{color if result else "#294256"}" '
            f'stroke-width="{1.8 if result else 1.1}" stroke-linecap="round"/>'
        )
        if result:
            links.append(
                f'<circle r="3.4" fill="{color}" class="data-packet">'
                f'<animateMotion dur="{2.4 + (index % 4) * 0.35:.2f}s" '
                f'begin="{-0.23 * index:.2f}s" repeatCount="indefinite">'
                f'<mpath href="#{path_id}"/></animateMotion></circle>'
            )
        tip = escape(f"{key.replace('_', ' ').title()} | {state} | score {score:.0%} | {reason}")
        nodes.append(
            f'<a href="?atlas_agent={key}" target="_self" aria-label="Inspect {label}">'
            f'<g class="agent-node" tabindex="0" role="img" aria-label="{tip}">'
            f"<title>{tip}</title>"
            f'<circle class="node-halo" cx="{x:.1f}" cy="{y:.1f}" r="29" '
            f'stroke="{color}" fill="#091827"/>'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="23" stroke="{color}" '
            f'stroke-opacity=".55" fill="url(#nodeGlass)"/>'
            f'<text x="{x:.1f}" y="{y - 2:.1f}" text-anchor="middle" class="node-label">{label}</text>'
            f'<text x="{x:.1f}" y="{y + 10:.1f}" text-anchor="middle" '
            f'class="node-state" fill="{color}">{state}</text></g></a>'
        )

    live = len(results)
    consensus = scan.consensus.side.value if scan else "WAITING"
    confidence = f"{scan.consensus.score:.0%}" if scan else "N/A"
    vetoes = counts["VETO"]
    if scan:
        quality = "DATA GATE PASS" if scan.data_quality.allowed else "DATA GATE BLOCKED"
        quality_color = "#43e6b1" if scan.data_quality.allowed else "#ffb454"
        core_state = "DATA QUALITY PASS" if scan.data_quality.allowed else "DATA QUALITY BLOCKED"
    elif error:
        quality, quality_color, core_state = "SCAN ERROR", "#ff789d", "FEED UNAVAILABLE"
    else:
        quality, quality_color, core_state = "AWAITING SCAN", "#ffc66d", "STANDBY"
    consensus_color = COLORS.get(consensus, "#91aabd")
    directional_total = counts["LONG"] + counts["SHORT"] + counts["HOLD"] + counts["VETO"]
    long_width = counts["LONG"] / max(directional_total, 1) * 100
    short_width = counts["SHORT"] / max(directional_total, 1) * 100
    hold_width = counts["HOLD"] / max(directional_total, 1) * 100

    template = """
<section class="atlas-neural" aria-label="Atlas neural command center">
 <header class="atlas-head">
  <div><div class="kicker">ATLAS / NEURAL COMMAND CENTER</div>
   <h2>Intelligence Core <span>×</span> 15 Specialist Network</h2>
   <p>Operational telemetry only. A channel illuminates when its specialist returns a result.</p>
  </div><div class="quality-badge" style="--badge:__QUALITY_COLOR__">● __QUALITY__</div>
 </header>
 <div class="neural-grid">
  <div class="network">
   <svg viewBox="0 0 720 455" role="img" aria-label="Three-dimensional Atlas core connected to fifteen specialists">
    <defs>
     <radialGradient id="coreGlass" cx="34%" cy="25%" r="78%">
      <stop offset="0%" stop-color="#d8ffff" stop-opacity=".98"/>
      <stop offset="13%" stop-color="#59e9e1" stop-opacity=".95"/>
      <stop offset="43%" stop-color="#176b83" stop-opacity=".98"/>
      <stop offset="78%" stop-color="#0a2943"/>
      <stop offset="100%" stop-color="#030b17"/>
     </radialGradient>
     <radialGradient id="nodeGlass" cx="30%" cy="25%">
      <stop offset="0%" stop-color="#21445a"/><stop offset="100%" stop-color="#071522"/>
     </radialGradient>
     <linearGradient id="coreRim" x1="0" y1="0" x2="1" y2="1">
      <stop stop-color="#b7ffff"/><stop offset=".45" stop-color="#36d9dc"/>
      <stop offset="1" stop-color="#596dff"/>
     </linearGradient>
     <filter id="coreGlow" x="-100%" y="-100%" width="300%" height="300%">
      <feGaussianBlur stdDeviation="9" result="blur"/>
      <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
     </filter>
     <filter id="softGlow" x="-100%" y="-100%" width="300%" height="300%">
      <feGaussianBlur stdDeviation="3" result="blur"/>
      <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
     </filter>
    </defs>
    <ellipse cx="360" cy="225" rx="315" ry="190" fill="none" stroke="#1c3b52" stroke-dasharray="2 9"/>
    __LINKS__
    <circle class="core-aura" cx="360" cy="225" r="91" fill="none" stroke="#4cebe1" stroke-opacity=".34"/>
    <circle class="orbit orbit-one" cx="360" cy="225" r="82" fill="none" stroke="url(#coreRim)" stroke-width="1.6" stroke-dasharray="28 9 4 9"/>
    <ellipse class="orbit orbit-two" cx="360" cy="225" rx="99" ry="42" fill="none" stroke="#6c9dff" stroke-opacity=".65" transform="rotate(-28 360 225)"/>
    <circle cx="360" cy="225" r="67" fill="#36dfe0" opacity=".18" filter="url(#coreGlow)"/>
    <circle cx="360" cy="225" r="59" fill="url(#coreGlass)" stroke="url(#coreRim)" stroke-width="2.6" filter="url(#softGlow)"/>
    <path d="M322 202 Q350 169 389 193" fill="none" stroke="#e0ffff" stroke-opacity=".65" stroke-width="3" stroke-linecap="round"/>
    <path d="M327 254 Q360 274 392 246" fill="none" stroke="#70f4ec" stroke-opacity=".4" stroke-width="2"/>
    <text x="360" y="220" text-anchor="middle" class="core-title">ATLAS</text>
    <text x="360" y="239" text-anchor="middle" class="core-sub">__CORE_STATE__</text>
    <circle cx="360" cy="184" r="3" fill="#e8ffff" filter="url(#softGlow)"/>
    __NODES__
   </svg>
   <div class="network-legend"><span><i class="legend-live"></i> TELEMETRY RECEIVED</span>
    <span><i class="legend-idle"></i> WAITING / NO RESULT</span>
    <span>HOVER NODES FOR EVIDENCE</span></div>
  </div>
  <aside class="core-console">
   <div class="console-card"><small>SPECIALISTS REPORTING</small><b>__LIVE__ <em>/ 15</em></b>
    <div class="mini-track"><i style="width:__LIVE_WIDTH__%"></i></div></div>
   <div class="console-card"><small>RESEARCH CONSENSUS</small>
    <b style="color:__CONSENSUS_COLOR__">__CONSENSUS__</b>
    <span>__CONFIDENCE__ weighted evidence share · not win probability</span></div>
   <div class="console-card"><small>ACTIVE VETOES</small><b>__VETOES__</b>
    <span>Any veto blocks entry authorization.</span></div>
   <div class="console-card"><small>VOTE DISTRIBUTION</small>
    <div class="vote-track"><i style="width:__LONG_WIDTH__%;background:#43e6b1"></i>
     <i style="width:__SHORT_WIDTH__%;background:#ff789d"></i>
     <i style="width:__HOLD_WIDTH__%;background:#ffc66d"></i></div>
    <span>LONG __LONG__ · SHORT __SHORT__ · HOLD __HOLD__ · VETO __VETO__ · WAIT __WAIT__</span></div>
   <div class="console-foot">CORE STATUS <b>__CORE_STATE__</b></div>
   <div class="console-note">Research and paper simulation only. This visualization cannot place orders or authorize live execution.</div>
  </aside>
 </div>
</section>
<style>
.atlas-neural{--cyan:#58eee4;margin:16px 0 20px;padding:19px 20px;border:1px solid #24516a;border-radius:17px;
 background:radial-gradient(ellipse at 48% 48%,#102d40 0%,#091a2a 48%,#06111d 100%);
 color:#e7f7ff;box-shadow:0 18px 55px #0007,inset 0 1px #6bdce51c}
.atlas-head{display:flex;justify-content:space-between;gap:16px;align-items:flex-start}
.atlas-head .kicker{font:10px 'IBM Plex Mono',monospace;letter-spacing:2px;color:#5ce9df}
.atlas-head h2{font-size:clamp(18px,2.1vw,25px);margin:7px 0;color:#f0fcff;letter-spacing:.2px}
.atlas-head h2 span{color:#5ce9df}.atlas-head p{font-size:11px;color:#91adbf;margin:0}
.quality-badge{white-space:nowrap;border:1px solid var(--badge);color:var(--badge);border-radius:30px;
 padding:7px 11px;font:10px 'IBM Plex Mono';background:#071522}
.neural-grid{display:grid;grid-template-columns:minmax(0,1fr) 205px;gap:14px;align-items:center;margin-top:8px}
.network svg{width:100%;height:auto;display:block;overflow:visible}
.active-route{stroke-dasharray:5 8;animation:atlasFlow 1.7s linear infinite;filter:drop-shadow(0 0 3px #4be9e0)}
.idle-route{opacity:.65;stroke-dasharray:2 8}
.data-packet{filter:drop-shadow(0 0 6px #8afff4)}
.core-aura{transform-box:fill-box;transform-origin:center;animation:atlasAura 3s ease-in-out infinite}
.orbit{transform-box:fill-box;transform-origin:center}
.orbit-one{animation:atlasSpin 18s linear infinite}.orbit-two{animation:atlasSpin 12s linear infinite reverse}
.agent-node{cursor:help;outline:none}.node-halo{stroke-width:1.8;filter:drop-shadow(0 0 5px currentColor)}
.agent-node:hover .node-halo,.agent-node:focus .node-halo{stroke-width:3.5;filter:drop-shadow(0 0 10px currentColor)}
.node-label{fill:#e8f7ff;font:600 8px 'IBM Plex Mono',monospace}
.node-state{font:6.5px 'IBM Plex Mono',monospace}
.core-title{fill:#f4ffff;font:800 19px Inter,sans-serif;letter-spacing:3px}
.core-sub{fill:#b3ffff;font:7px 'IBM Plex Mono',monospace;letter-spacing:1px}
.network-legend{display:flex;justify-content:center;gap:17px;flex-wrap:wrap;color:#7392a9;font:8px 'IBM Plex Mono';letter-spacing:.6px}
.network-legend span{display:flex;align-items:center;gap:6px}
.network-legend i{width:7px;height:7px;border-radius:50%;display:inline-block}
.legend-live{background:#58eee4;box-shadow:0 0 8px #58eee4}.legend-idle{background:#425b70}
.core-console{display:grid;gap:8px}
.console-card{background:linear-gradient(145deg,#10283a,#091725);border:1px solid #23445a;border-radius:10px;padding:10px 11px}
.console-card small{display:block;color:#80a0b6;font:8px 'IBM Plex Mono';letter-spacing:1px}
.console-card b{display:block;font:700 19px Inter,sans-serif;margin:5px 0;color:#effcff}
.console-card b em{font:10px 'IBM Plex Mono';color:#7595aa;font-style:normal}
.console-card span{display:block;color:#91aabd;font-size:10px;line-height:1.45}
.mini-track,.vote-track{height:5px;background:#1b3548;border-radius:8px;overflow:hidden;display:flex;margin-top:7px}
.mini-track i{height:100%;background:linear-gradient(90deg,#258ca9,#62f5df);box-shadow:0 0 8px #4be9e0}
.vote-track i{height:100%}
.console-foot{display:flex;justify-content:space-between;gap:8px;color:#7898ae;font:8px 'IBM Plex Mono';padding:5px 2px}
.console-foot b{color:#62e9d7}.console-note{font-size:10px;line-height:1.5;color:#9ab2c2;border-left:2px solid #4ad9d3;padding:7px 9px;background:#081622}
@keyframes atlasFlow{to{stroke-dashoffset:-26}}
@keyframes atlasAura{0%,100%{opacity:.25;transform:scale(.96)}50%{opacity:.9;transform:scale(1.07)}}
@keyframes atlasSpin{to{transform:rotate(360deg)}}
@media(prefers-reduced-motion:reduce){.atlas-neural *{animation:none!important}}
@media(max-width:820px){.neural-grid{grid-template-columns:1fr}.core-console{grid-template-columns:repeat(2,minmax(0,1fr))}
 .atlas-head{display:block}.quality-badge{display:inline-block;margin-top:10px}}
@media(max-width:520px){.atlas-neural{padding:13px}.core-console{grid-template-columns:1fr}.network-legend{gap:8px}}
</style>
"""
    replacements = {
        "__QUALITY__": quality,
        "__QUALITY_COLOR__": quality_color,
        "__LINKS__": "".join(links),
        "__NODES__": "".join(nodes),
        "__LIVE__": str(live),
        "__LIVE_WIDTH__": f"{live / 15 * 100:.1f}",
        "__CONSENSUS__": escape(consensus),
        "__CONSENSUS_COLOR__": consensus_color,
        "__CONFIDENCE__": confidence,
        "__VETOES__": str(vetoes),
        "__LONG_WIDTH__": f"{long_width:.1f}",
        "__SHORT_WIDTH__": f"{short_width:.1f}",
        "__HOLD_WIDTH__": f"{hold_width:.1f}",
        "__LONG__": str(counts["LONG"]),
        "__SHORT__": str(counts["SHORT"]),
        "__HOLD__": str(counts["HOLD"]),
        "__VETO__": str(counts["VETO"]),
        "__WAIT__": str(counts["WAIT"]),
        "__CORE_STATE__": core_state,
    }
    for key, value in replacements.items():
        template = template.replace(key, value)
    return template
