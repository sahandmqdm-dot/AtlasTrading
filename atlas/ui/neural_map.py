"""Live SVG neural orchestration map."""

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


def render_neural_map(scan: Any | None) -> str:
    """Build the network from real agent results; never fabricate live states."""
    results = {item.agent: item for item in scan.agent_results} if scan else {}
    counts = {"LONG": 0, "SHORT": 0, "HOLD": 0, "VETO": 0}
    links, nodes = [], []
    cx, cy, radius = 360, 218, 154

    for index, (key, label) in enumerate(ROSTER):
        angle = -pi / 2 + 2 * pi * index / 15
        x = cx + radius * cos(angle)
        y = cy + radius * sin(angle)
        links.append(
            f'<line x1="{x:.1f}" y1="{y:.1f}" x2="{cx}" y2="{cy}" '
            'stroke="#31546b" stroke-width="1.2"/>'
        )
        result = results.get(key)
        if result:
            state = "VETO" if result.veto else result.side.value
            score = result.score
            reason = "; ".join(result.reasons)
            color = {
                "LONG": "#45dfb0",
                "SHORT": "#ff7c9d",
                "HOLD": "#7f9bb3",
                "VETO": "#ffc66d",
            }[state]
            counts[state] += 1
        else:
            state, score = "WAIT", 0.0
            reason, color = "Run a live scan to populate this specialist.", "#52677b"
        tip = escape(
            f"{key.replace('_', ' ').title()} | {state} | confidence {score:.0%} | {reason}"
        )
        nodes.append(
            f'<g class="atlas-node"><title>{tip}</title>'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="27" fill="#0b1d2d" '
            f'stroke="{color}" stroke-width="2"/>'
            f'<text x="{x:.1f}" y="{y - 2:.1f}" text-anchor="middle" '
            f'class="node-label">{label}</text>'
            f'<text x="{x:.1f}" y="{y + 11:.1f}" text-anchor="middle" '
            f'class="node-state">{state}</text></g>'
        )

    live = len(results)
    consensus = scan.consensus.side.value if scan else "WAITING"
    confidence = f"{scan.consensus.score:.0%}" if scan else "—"
    vetoes = sum(1 for item in results.values() if item.veto)
    quality = (
        "DATA GATE PASS"
        if scan and scan.data_quality.allowed
        else "DATA GATE BLOCKED"
        if scan
        else "AWAITING LIVE SCAN"
    )
    consensus_color = {
        "LONG": "#45dfb0",
        "SHORT": "#ff7c9d",
        "HOLD": "#ffc66d",
    }.get(consensus, "#7f9bb3")

    template = """
<section class="atlas-neural">
 <header><div><div class="kicker">03 / NEURAL ORCHESTRATION MAP</div>
 <h3>15 specialist nodes <span>→</span> one decision core</h3>
 <p>Live telemetry from the latest scan. Hover a node to inspect its evidence.</p>
 </div><label>__QUALITY__</label></header>
 <div class="neural-grid"><div class="network">
 <svg viewBox="0 0 720 440" role="img"
 aria-label="Fifteen specialists connected to the Atlas orchestrator">
 __LINKS__
 <circle cx="360" cy="218" r="65" fill="#102f42" stroke="#55dcd4" stroke-width="2"/>
 <circle cx="360" cy="218" r="54" fill="none" stroke="#55dcd4"
 stroke-opacity=".55" stroke-dasharray="3 6"/>
 <text x="360" y="212" text-anchor="middle" class="core-title">ATLAS</text>
 <text x="360" y="232" text-anchor="middle" class="core-sub">ORCHESTRATOR</text>
 __NODES__
 </svg></div><aside>
 <div class="stat"><small>AGENTS EVALUATED</small><b>__LIVE__/15</b></div>
 <div class="stat"><small>RESEARCH CONSENSUS</small>
 <b style="color:__COLOR__">__CONSENSUS__</b><span>__CONFIDENCE__ confidence</span></div>
 <div class="stat"><small>ACTIVE VETOES</small><b>__VETOES__</b>
 <span>Any active veto blocks entry</span></div>
 <div class="stat"><small>VOTE DISTRIBUTION</small>
 <div class="votes"><i style="width:__LONG_WIDTH__%;background:#45dfb0"></i></div>
 <span>LONG __LONG__ · SHORT __SHORT__ · HOLD __HOLD__ · VETO __VETO__</span></div>
 <div class="rule">Wallet balance and account equity are excluded.
 Paper sizing uses a separate virtual ledger and cannot change directional votes.</div>
 </aside></div>
</section>
<style>
.atlas-neural{margin:18px 0;padding:18px;border:1px solid #21465d;
border-radius:14px;background:linear-gradient(145deg,#0b1b2b,#07111e);color:#e5f3ff}
.atlas-neural header{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}
.atlas-neural .kicker{font:10px 'IBM Plex Mono',monospace;letter-spacing:1.8px;color:#52e4d7}
.atlas-neural h3{font-size:20px;margin:7px 0;font-weight:750}
.atlas-neural h3 span{color:#52e4d7}
.atlas-neural p{font-size:11px;color:#8ca8bc;margin:0}
.atlas-neural header label{font:9px 'IBM Plex Mono';padding:6px 9px;
border:1px solid #28566a;border-radius:20px;color:#65e8d8;white-space:nowrap}
.neural-grid{display:grid;grid-template-columns:minmax(0,1fr) 185px;
gap:12px;align-items:center;margin-top:10px}
.network svg{width:100%;height:auto;display:block;max-height:460px}
.node-label{fill:#e5f3ff;font:600 8px 'IBM Plex Mono',monospace}
.node-state{fill:#9cb4c7;font:6px 'IBM Plex Mono',monospace}
.atlas-node{cursor:help}
.atlas-node:hover circle{stroke-width:3}
.core-title{fill:#f1ffff;font:800 17px Inter,sans-serif;letter-spacing:3px}
.core-sub{fill:#74d9e7;font:8px 'IBM Plex Mono',monospace;letter-spacing:1px}
.neural-grid aside{display:grid;gap:8px}
.stat{padding:10px;border:1px solid #1c3b50;border-radius:9px;background:#0c2030}
.stat small{display:block;color:#7f9db2;font:8px 'IBM Plex Mono';letter-spacing:1px}
.stat b{display:block;font-size:18px;margin:5px 0}
.stat span{font-size:9px;color:#8ca8bc;line-height:1.5}
.votes{height:5px;background:#20384b;border-radius:8px;overflow:hidden;margin:8px 0}
.votes i{display:block;height:100%;border-radius:8px}
.rule{font-size:9px;line-height:1.55;color:#9ab0c2;padding:9px;
border-left:2px solid #43c9c4;background:#0a1926}
@media(max-width:760px){.neural-grid{grid-template-columns:1fr}
.neural-grid aside{grid-template-columns:1fr 1fr}
.atlas-neural header{display:block}.atlas-neural header label{display:inline-block;margin-top:10px}}
</style>
"""
    replacements = {
        "__QUALITY__": quality,
        "__LINKS__": "".join(links),
        "__NODES__": "".join(nodes),
        "__LIVE__": str(live),
        "__COLOR__": consensus_color,
        "__CONSENSUS__": consensus,
        "__CONFIDENCE__": confidence,
        "__VETOES__": str(vetoes),
        "__LONG_WIDTH__": f"{counts['LONG'] / 15 * 100:.1f}",
        "__LONG__": str(counts["LONG"]),
        "__SHORT__": str(counts["SHORT"]),
        "__HOLD__": str(counts["HOLD"]),
        "__VETO__": str(counts["VETO"]),
    }
    for key, value in replacements.items():
        template = template.replace(key, value)
    return template
