"""Three.js neural command center using real specialist telemetry.

Three.js is bundled locally to avoid runtime CDN dependence. If WebGL is unavailable,
the component falls back to a data-grounded 2D network rather than fake activity.
"""

from __future__ import annotations

import json
from html import escape
from pathlib import Path
from typing import Any

import streamlit as st

from atlas.ui.neural_map import COLORS, ROSTER
from atlas.analysis.specialist_feedback import (
    classify_chief_feedback, specialist_evidence_family, summarize_chief_feedback,
)


def build_neural_scene_payload(
    scan: Any | None, error: str | None = None, chief_decision: Any | None = None
) -> dict[str, Any]:
    """Build a JSON-safe scene from the latest scan; missing agents remain idle."""
    results = {item.agent: item for item in scan.agent_results} if scan else {}
    links = {item.agent: item for item in getattr(scan, "intelligence_links", ())} if scan else {}
    agents: list[dict[str, Any]] = []
    counts = {state: 0 for state in COLORS}

    for key, label in ROSTER:
        item = results.get(key)
        if item is None:
            state, score, reasons, eligible = "WAIT", 0.0, ["No result in latest scan"], False
        else:
            state = "VETO" if item.veto else item.side.value
            if state not in COLORS:
                state = "WAIT"
            score = float(item.score)
            reasons = [str(reason) for reason in item.reasons[:4]]
            eligible = bool(item.eligible)
        counts[state] += 1
        agents.append(
            {
                "id": key,
                "label": label,
                "state": state,
                "score": max(0.0, min(1.0, score)),
                "eligible": eligible,
                "reasons": reasons,
                "color": COLORS[state],
                "active": item is not None,
                "weighted_influence": float(getattr(links.get(key), "weighted_influence", 0.0) or 0.0),
                "consensus_role": getattr(links.get(key), "consensus_role", "NOT_LINKED"),
                "adjudicator_role": getattr(links.get(key), "adjudicator_role", "NOT_REVIEWED"),
                "evidence_family": specialist_evidence_family(key),
                "chief_feedback": classify_chief_feedback(
                    item,
                    getattr(scan, "final_decision", None) if scan is not None else None,
                    chief_decision,
                ),
            }
        )

    if scan is not None:
        core_state = "RESEARCH ACTIVE" if scan.data_quality.allowed else "RESEARCH BLOCKED"
        consensus = scan.consensus.side.value
        confidence = float(scan.consensus.score)
        gate = "PASS" if scan.data_quality.allowed else "BLOCKED"
    elif error:
        core_state, consensus, confidence, gate = "FEED UNAVAILABLE", "WAIT", 0.0, "ERROR"
    else:
        core_state, consensus, confidence, gate = "STANDBY", "WAIT", 0.0, "WAITING"

    final = getattr(scan, "final_decision", None) if scan is not None else None
    decision = {
        "side": str(getattr(final, "side", "WAIT")),
        "status": str(getattr(final, "status", "NOT_AVAILABLE")),
        "confidence": float(getattr(final, "confidence", 0.0) or 0.0),
        "reasoning": [str(reason) for reason in getattr(final, "reasoning", ())[:3]],
    }
    chief = {
        "recommendation": str(getattr(chief_decision, "recommendation", "NO_TRADE")),
        "status": str(getattr(chief_decision, "status", "NOT_EVALUATED")),
        "evidence_strength": float(getattr(chief_decision, "evidence_strength_score", 0.0) or 0.0),
        "direction": str(getattr(chief_decision, "direction", "") or ""),
        "blockers": [str(reason) for reason in getattr(chief_decision, "blockers", ())[:3]],
    }
    return {
        "agents": agents,
        "chief": chief,
        "counts": counts,
        "core_state": core_state,
        "consensus": consensus,
        "confidence": confidence,
        "gate": gate,
        "decision": decision,
        "error": str(error or ""),
        "reporting": len(results),
        "linked_reporting": len(links),
        "bridge_status": "CONNECTED" if len(links) == 15 and len(results) == 15 else "INCOMPLETE",
        "evidence_family_counts": {
            family: sum(1 for link in links.values() if link.evidence_family == family)
            for family in sorted({link.evidence_family for link in links.values()})
        },
        "chief_feedback_counts": summarize_chief_feedback(agents),
    }


def render_3d_neural_map(
    scan: Any | None, error: str | None = None, chief_decision: Any | None = None
) -> None:
    """Render a true WebGL scene inside a responsive Streamlit component."""
    payload = json.dumps(
        build_neural_scene_payload(scan, error, chief_decision), ensure_ascii=True
    ).replace("</", "<\\/")
    html = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
*{box-sizing:border-box}html,body{margin:0;background:#050b15;color:#eafaff;font-family:Inter,Segoe UI,Arial,sans-serif}
#shell{height:690px;position:relative;overflow:hidden;border:1px solid #21445b;border-radius:18px;
background:radial-gradient(ellipse at 50% 45%,#102c43 0%,#071522 52%,#040912 100%)}
#scene{position:absolute;inset:0;width:100%;height:100%;display:block}
#top{position:absolute;top:17px;left:20px;right:20px;display:flex;justify-content:space-between;gap:12px;pointer-events:none}
.kicker{font:10px ui-monospace,monospace;letter-spacing:2px;color:#61e9e3}
h2{font-size:22px;margin:6px 0 4px;letter-spacing:.2px}p{margin:0;color:#86a8bc;font-size:11px}
.badge{align-self:flex-start;border:1px solid #2a7580;border-radius:30px;padding:8px 12px;
font:10px ui-monospace,monospace;color:#72f1e2;background:#061522d9}
#stats{position:absolute;right:18px;top:105px;width:185px;display:grid;gap:8px;pointer-events:none}
.card{background:#091a2be8;border:1px solid #24475e;border-radius:10px;padding:10px 12px;backdrop-filter:blur(8px)}
.card small{display:block;color:#81a4b9;font:9px ui-monospace,monospace;letter-spacing:1px}
.card strong{display:block;font-size:19px;margin:5px 0;color:#e9ffff}
.card span{font-size:9px;color:#8baabd;line-height:1.4}
#detail{position:absolute;left:18px;bottom:18px;max-width:min(440px,calc(100% - 36px));
padding:11px 14px;background:#071725eF;border:1px solid #2c586d;border-radius:11px;
font-size:11px;line-height:1.55;pointer-events:none}
#detail b{color:#69eee4;font:11px ui-monospace,monospace}
#reset-view{position:absolute;right:20px;bottom:58px;border:1px solid #34758a;border-radius:8px;padding:8px 12px;background:#092033;color:#9df8ef;font:10px ui-monospace,monospace;cursor:pointer}
#reset-view:hover{background:#12364a}
#footer{position:absolute;left:20px;right:20px;bottom:18px;text-align:right;color:#6e91a7;
font:9px ui-monospace,monospace;pointer-events:none}
#fallback{display:none;position:absolute;inset:0;place-items:center;text-align:center;padding:30px;color:#9cb6c8}
@media(max-width:700px){#shell{height:620px}h2{font-size:17px}#stats{top:auto;bottom:100px;left:12px;right:12px;width:auto;grid-template-columns:repeat(2,minmax(0,1fr))}
#stats .card{padding:8px}#footer{display:none}#detail{bottom:12px}}
@media(prefers-reduced-motion:reduce){*{scroll-behavior:auto}}
</style></head><body>
<div id="shell">
<canvas id="scene"></canvas>
<div id="top"><div><div class="kicker">ATLAS / 3D NEURAL COMMAND CENTER</div>
<h2>Intelligence Core x 15 Specialist Network</h2>
<p>Three-dimensional specialist topology | report-to-core telemetry</p></div>
<div class="badge" id="gate">DATA GATE __GATE__</div></div>
<div id="stats">
<div class="card"><small>REPORTING SPECIALISTS</small><strong id="reporting">__REPORTING__ / 15</strong><span>Only returned reports are active</span></div>
<div class="card"><small>CHIEF INTELLIGENCE</small><strong id="consensus">__ACI_RECOMMENDATION__</strong><span id="confidence">__ACI_STATUS__ | __ACI_STRENGTH__ evidence strength | weighted consensus __CONSENSUS__</span></div>
<div class="card"><small>ACTIVE VETOES</small><strong id="vetoes">__VETOES__</strong><span>Veto blocks entry authorization</span></div>
<div class="card"><small>CORE STATUS</small><strong id="corestate">__CORE_STATE__</strong><span>Research / paper simulation only</span></div>
</div>
<div id="detail"><b>SELECT A SPECIALIST</b><br>Click any node to inspect its actual latest report. Drag to orbit | scroll to zoom.</div>
<button id="reset-view" type="button">RESET VIEW</button>
<div id="footer">REPORT ROUTES SHOW RECEIVED REPORTS | AMBIENT PARTICLES ARE DECORATIVE</div>
<div id="fallback">The local 3D runtime could not start. WebGL may be unavailable or blocked. A data-based 2D network fallback will be shown.<br><br>No synthetic agent activity is being displayed.</div>
</div>
<script type="application/json" id="atlas-data">__PAYLOAD__</script>
<script>__THREE_BUNDLE__</script>
<script>
const data=JSON.parse(document.getElementById('atlas-data').textContent);
const fallback=document.getElementById('fallback');
try{
 if(!window.AtlasThree)throw new Error('Local Three.js bundle did not initialize');
 const {THREE,OrbitControls}=window.AtlasThree;
 const probe=document.createElement('canvas');
 if(!probe.getContext('webgl2')&&!probe.getContext('webgl'))throw new Error('WebGL unavailable');
 const canvas=document.querySelector('#scene'), shell=document.querySelector('#shell');
 const renderer=new THREE.WebGLRenderer({canvas,antialias:true,alpha:true});
 renderer.setPixelRatio(Math.min(devicePixelRatio,2));renderer.setSize(shell.clientWidth,shell.clientHeight);
 renderer.outputColorSpace=THREE.SRGBColorSpace;renderer.toneMapping=THREE.ACESFilmicToneMapping;
 const scene=new THREE.Scene();scene.fog=new THREE.FogExp2(0x061321,.035);
 const camera=new THREE.PerspectiveCamera(42,shell.clientWidth/shell.clientHeight,.1,100);
 camera.position.set(0,1.1,10.8);
 const controls=new OrbitControls(camera,renderer.domElement);controls.enableDamping=true;
 controls.minDistance=6;controls.maxDistance=16;controls.target.set(0,0,0);
 scene.add(new THREE.AmbientLight(0x6da9c8,1.25));
 const cyan=new THREE.PointLight(0x4cf4ee,55,18);cyan.position.set(-3,3,4);scene.add(cyan);
 const pink=new THREE.PointLight(0xff4fc8,34,16);pink.position.set(3,-2,-2);scene.add(pink);
 const blue=new THREE.PointLight(0x477dff,30,15);blue.position.set(0,3,-4);scene.add(blue);
 const core=new THREE.Group();scene.add(core);
 // Procedural organic membrane: a smooth UV sphere with deterministic folded ridges
 // and a shallow central cleft, avoiding external model assets or runtime randomness.
 const coreGeo=new THREE.SphereGeometry(1.15,112,80);
 const corePosition=coreGeo.attributes.position;
 for(let i=0;i<corePosition.count;i++){
   const x=corePosition.getX(i),y=corePosition.getY(i),z=corePosition.getZ(i);
   const length=Math.max(1e-6,Math.sqrt(x*x+y*y+z*z));
   const nx=x/length,ny=y/length,nz=z/length;
   const folds=Math.sin(nx*13+ny*5)*Math.sin(nz*11-ny*4)*.035
     +Math.sin(ny*17+nz*6)*Math.sin(nx*8+nz*3)*.022
     +Math.cos(nz*19-nx*4)*.012;
   const cleft=Math.exp(-Math.pow(nx/.105,2))*.075*(.45+Math.abs(ny)*.55);
   const lobes=.045*Math.sin(nx*3.2+ny*1.7)*Math.cos(nz*3.8-ny*1.2);
   const radius=1+folds+lobes-cleft;
   corePosition.setXYZ(i,nx*length*radius,ny*length*radius,nz*length*radius);
 }
 corePosition.needsUpdate=true;coreGeo.computeVertexNormals();
 const coreMat=new THREE.MeshPhysicalMaterial({color:0x168d9b,metalness:.16,roughness:.3,
 transmission:.12,thickness:1.35,clearcoat:1,clearcoatRoughness:.16,
 emissive:0x064957,emissiveIntensity:1.35});
 const vetoActive=data.counts.VETO>0;
 const coreTone=data.gate==='ERROR'?0xff6b72:(data.gate==='BLOCKED'?0xffa34d:
   (vetoActive?0xffa34d:({LONG:0x45e6c7,SHORT:0xff6cae,HOLD:0xffc66d,WAIT:0x39b9c4})[data.consensus]||0x39b9c4));
 coreMat.color.setHex(coreTone);coreMat.emissive.setHex(coreTone);
 coreMat.emissiveIntensity=data.gate==='PASS'?.7+Math.max(0,Math.min(1,data.confidence))*1.15:.42;
 const coreMesh=new THREE.Mesh(coreGeo,coreMat);core.add(coreMesh);
 const wire=new THREE.Mesh(coreGeo,new THREE.MeshBasicMaterial({color:0x70fff4,wireframe:true,transparent:true,opacity:.105}));
 wire.scale.setScalar(1.009);core.add(wire);
 // Paired translucent hemispheric lobes give the core a recognizable neural silhouette.
 const lobeGeo=new THREE.SphereGeometry(.76,56,40);
 const lobeMat=new THREE.MeshPhysicalMaterial({color:0x27c4c4,transparent:true,opacity:.22,
 roughness:.2,metalness:.08,emissive:0x07505b,emissiveIntensity:.8,clearcoat:1,depthWrite:false});
 for(const side of [-1,1]){
   const lobe=new THREE.Mesh(lobeGeo,lobeMat);
   lobe.scale.set(.82,1.08,.92);lobe.position.set(side*.39,.02,.015);
   core.add(lobe);
 }
 const inner=new THREE.Mesh(new THREE.SphereGeometry(.62,56,40),new THREE.MeshBasicMaterial({color:0x39dfe0,transparent:true,opacity:.105}));
 core.add(inner);
 const halo=new THREE.Mesh(new THREE.SphereGeometry(1.5,56,48),new THREE.MeshBasicMaterial({color:0x22cbd2,transparent:true,opacity:.052,side:THREE.BackSide}));
 core.add(halo);
 const rings=[];
 for(let i=0;i<3;i++){const ring=new THREE.Mesh(new THREE.TorusGeometry(1.55+i*.22,.009,8,180),
 new THREE.MeshBasicMaterial({color:[0x52f2e7,0x7a9cff,0xff65d0][i],transparent:true,opacity:.62}));
 ring.rotation.set(.7+i*.8,.4+i*.5,.2+i);scene.add(ring);rings.push(ring)}
 const positions=data.agents.map((a,i)=>{const phi=Math.acos(1-2*(i+.5)/15),theta=Math.PI*(1+Math.sqrt(5))*i;
 return new THREE.Vector3(3.45*Math.sin(phi)*Math.cos(theta),3.05*Math.cos(phi),3.45*Math.sin(phi)*Math.sin(theta))});
 const nodes=[],routes=[],packets=[];
 const colorOf=s=>new THREE.Color(({LONG:0x43e6b1,SHORT:0xff789d,HOLD:0xffc66d,VETO:0xff9d45,WAIT:0x58768c})[s]||0x58768c);
 data.agents.forEach((agent,i)=>{
 const p=positions[i],col=colorOf(agent.state),g=new THREE.Group();g.position.copy(p);scene.add(g);
 const sphere=new THREE.Mesh(new THREE.SphereGeometry(.16,24,20),new THREE.MeshPhysicalMaterial({
 color:col,emissive:col,emissiveIntensity:agent.active?1.4:.12,metalness:.18,roughness:.25}));
 g.add(sphere);
 const glow=new THREE.Mesh(new THREE.SphereGeometry(.25,20,16),new THREE.MeshBasicMaterial({color:col,transparent:true,opacity:agent.active?.16:.045}));
 g.add(glow);
 const labelCanvas=document.createElement('canvas');labelCanvas.width=256;labelCanvas.height=64;
 const ctx=labelCanvas.getContext('2d');ctx.font='bold 27px Arial';ctx.textAlign='center';ctx.fillStyle='#dffaff';ctx.fillText(agent.label,128,39);
 const tex=new THREE.CanvasTexture(labelCanvas);const sprite=new THREE.Sprite(new THREE.SpriteMaterial({map:tex,transparent:true,depthWrite:false}));
 sprite.scale.set(.86,.22,1);sprite.position.y=-.34;g.add(sprite);
 nodes.push({group:g,sphere,glow,agent,index:i});
 const curve=new THREE.QuadraticBezierCurve3(p.clone(),p.clone().multiplyScalar(.45).add(new THREE.Vector3(0,.25,0)),new THREE.Vector3(0,0,0));
 const points=curve.getPoints(48),geom=new THREE.BufferGeometry().setFromPoints(points);
 const line=new THREE.Line(geom,new THREE.LineBasicMaterial({color:col,transparent:true,opacity:agent.active?.52:.12}));
 scene.add(line);routes.push(line);
 if(agent.active){
 const packetMaterial=new THREE.MeshBasicMaterial({color:col});
 const reportPacket=new THREE.Mesh(new THREE.SphereGeometry(.045,12,10),packetMaterial);
 scene.add(reportPacket);
 packets.push({mesh:reportPacket,curve,offset:i*.071,reverse:false});
 }
 });
 // Decorative ambient dust; never represented as data packets.
 const dustGeo=new THREE.BufferGeometry(),dust=[];
 for(let i=0;i<380;i++)dust.push((Math.random()-.5)*14,(Math.random()-.5)*9,(Math.random()-.5)*12);
 dustGeo.setAttribute('position',new THREE.Float32BufferAttribute(dust,3));
 scene.add(new THREE.Points(dustGeo,new THREE.PointsMaterial({color:0x78c9dd,size:.018,transparent:true,opacity:.38})));
 const raycaster=new THREE.Raycaster(),pointer=new THREE.Vector2();
 const detail=document.querySelector('#detail');
 let focusTarget=null,focusCamera=null;
 renderer.domElement.addEventListener('pointerdown',e=>{const r=renderer.domElement.getBoundingClientRect();
 pointer.set((e.clientX-r.left)/r.width*2-1,-((e.clientY-r.top)/r.height)*2+1)});
 renderer.domElement.addEventListener('click',()=>{raycaster.setFromCamera(pointer,camera);
 const hits=raycaster.intersectObjects(nodes.map(n=>n.sphere),false);if(!hits.length)return;
 const n=nodes.find(x=>x.sphere===hits[0].object),a=n.agent;
 nodes.forEach(node=>{node.sphere.scale.setScalar(node===n?1.55:1);
 node.glow.material.opacity=node===n?.34:(node.agent.active?.16:.045)});
 const cameraOffset=camera.position.clone().sub(controls.target);
 focusTarget=n.group.position.clone();focusCamera=n.group.position.clone().add(cameraOffset);
 detail.innerHTML='<b>'+a.label+' / '+a.state+'</b><br>Evidence family: '+a.evidence_family+' | Chief feedback: '+a.chief_feedback+' | Consensus: '+a.consensus_role+' | Influence: '+Number(a.weighted_influence||0).toFixed(3)+' | Adjudicator: '+a.adjudicator_role+
 '<br>Score: '+(a.score*100).toFixed(1)+'% | '+(a.eligible?'Eligible':'Not eligible')+
 '<br>'+a.reasons.map(x=>String(x).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))).join('<br>')});
 document.querySelector('#reset-view').addEventListener('click',()=>{
 nodes.forEach(node=>{node.sphere.scale.setScalar(1);
 node.glow.material.opacity=node.agent.active?.16:.045});
 focusTarget=new THREE.Vector3(0,0,0);focusCamera=new THREE.Vector3(0,1.1,10.8);
 detail.innerHTML='<b>SELECT A SPECIALIST</b><br>Click any node to inspect its actual latest report.';
 });
 document.querySelector('#reporting').textContent=data.reporting+' / 15';
 document.querySelector('#consensus').textContent=data.chief.recommendation;
 document.querySelector('#confidence').textContent=data.chief.status+' | '+(data.chief.evidence_strength*100).toFixed(1)+'% heuristic evidence strength | weighted consensus '+data.consensus;
 document.querySelector('#vetoes').textContent=data.counts.VETO;
 document.querySelector('#corestate').textContent=data.core_state;
 document.querySelector('#gate').textContent='DATA GATE '+data.gate;
 const finalDecision=data.decision;
 document.querySelector('#footer').textContent='FINAL: '+finalDecision.side+' / '+finalDecision.status+' | CHIEF: '+data.chief.recommendation+' / '+data.chief.status+' | ACCEPTED '+data.chief_feedback_counts.ACCEPTED_BY_CHIEF+' | ALIGNED/BLOCKED '+data.chief_feedback_counts.ALIGNED_BUT_CHIEF_BLOCKED+' | CONFLICTS '+data.chief_feedback_counts.CONFLICTS_WITH_ADJUDICATOR+' | VETO '+data.chief_feedback_counts.VETO+' | LINK '+data.linked_reporting+'/15 ('+data.bridge_status+') | REPORTS '+data.reporting+'/15';
 const clock=new THREE.Clock();let elapsed=0;
 function animate(){requestAnimationFrame(animate);const dt=Math.min(clock.getDelta(),.05);elapsed+=dt;const t=elapsed;
 core.rotation.y=t*.17;core.rotation.x=Math.sin(t*.19)*.12;
 coreMesh.scale.setScalar(1+Math.sin(t*1.5)*(.009+(data.gate==='PASS'?Math.max(0,Math.min(1,data.confidence))*.012:0)));
 if(vetoActive){coreMat.emissiveIntensity=.95+Math.sin(t*3.2)*.22;}
 wire.rotation.set(t*.11,t*-.14,t*.08);inner.rotation.y=-t*.3;
 rings.forEach((r,i)=>{r.rotation.x+=.0015*(i+1);r.rotation.y+=.001*(i+1)});
 nodes.forEach((n,i)=>{n.group.position.y=positions[i].y+Math.sin(t*.75+i)*.055;
 n.glow.scale.setScalar(1+Math.sin(t*2+i)*.12)});
 packets.forEach(p=>{const progress=(t*.16+p.offset)%1;
 p.mesh.position.copy(p.curve.getPoint(p.reverse?1-progress:progress))});
 if(focusTarget&&focusCamera){const smooth=1-Math.exp(-3.2*dt);
 controls.target.lerp(focusTarget,smooth);camera.position.lerp(focusCamera,smooth);
 if(controls.target.distanceTo(focusTarget)<.002&&camera.position.distanceTo(focusCamera)<.003){controls.target.copy(focusTarget);camera.position.copy(focusCamera)}}
 controls.update();renderer.render(scene,camera)}
 animate();
 new ResizeObserver(()=>{const w=shell.clientWidth,h=shell.clientHeight;camera.aspect=w/h;camera.updateProjectionMatrix();renderer.setSize(w,h)}).observe(shell);
}catch(err){
 console.error('Atlas 3D renderer unavailable',err);
 document.querySelector('#scene').style.display='none';
 fallback.style.display='grid';
 fallback.innerHTML='';
 const wrap=document.createElement('div');
 const title=document.createElement('b');title.textContent='3D UNAVAILABLE - 2D FALLBACK';title.style.cssText='color:#ffb36b;font:12px ui-monospace';wrap.append(title);
 const msg=document.createElement('p');msg.textContent='Renderer diagnostic: '+String(err?.message||err);msg.style.cssText='margin:8px 0 14px;color:#9cb6c8';wrap.append(msg);
 const note=document.createElement('p');note.textContent='No synthetic agent activity is being displayed.';wrap.append(note);
 const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 520 300');svg.style.cssText='width:min(520px,100%);height:auto';
 const center=document.createElementNS(svg.namespaceURI,'circle');center.setAttribute('cx','260');center.setAttribute('cy','150');center.setAttribute('r','67');center.setAttribute('fill','#102d44');center.setAttribute('stroke','#35d7df');center.setAttribute('stroke-width','2');svg.append(center);
 const coreLabel=document.createElementNS(svg.namespaceURI,'text');coreLabel.setAttribute('x','260');coreLabel.setAttribute('y','145');coreLabel.setAttribute('fill','#b5ffff');coreLabel.setAttribute('text-anchor','middle');coreLabel.setAttribute('font-size','13');coreLabel.textContent='ATLAS CORE';svg.append(coreLabel);
 const state=document.createElementNS(svg.namespaceURI,'text');state.setAttribute('x','260');state.setAttribute('y','166');state.setAttribute('fill','#78c6d4');state.setAttribute('text-anchor','middle');state.setAttribute('font-size','10');state.textContent=data.core_state;svg.append(state);
 const palette={LONG:'#43e6b1',SHORT:'#ff789d',HOLD:'#ffc66d',VETO:'#ff9d45',WAIT:'#58768c'};
 data.agents.forEach((a,i)=>{const angle=-Math.PI/2+i*2*Math.PI/15,x=260+Math.cos(angle)*125,y=150+Math.sin(angle)*112,col=palette[a.state]||palette.WAIT;
 const line=document.createElementNS(svg.namespaceURI,'line');line.setAttribute('x1','260');line.setAttribute('y1','150');line.setAttribute('x2',x);line.setAttribute('y2',y);line.setAttribute('stroke',col);line.setAttribute('stroke-opacity',a.active?'.55':'.13');svg.append(line);
 const node=document.createElementNS(svg.namespaceURI,'circle');node.setAttribute('cx',x);node.setAttribute('cy',y);node.setAttribute('r','9');node.setAttribute('fill',col);node.setAttribute('opacity',a.active?'1':'.35');svg.append(node);
 const label=document.createElementNS(svg.namespaceURI,'text');label.setAttribute('x',x);label.setAttribute('y',y+20);label.setAttribute('fill','#d6f5ff');label.setAttribute('font-size','8');label.setAttribute('text-anchor','middle');label.textContent=a.label;svg.append(label);
 });wrap.append(svg);fallback.append(wrap);
}
</script></body></html>"""
    scene_data = build_neural_scene_payload(scan, error, chief_decision)
    bundle_path = Path(__file__).parent / "static" / "three_neural_bundle.js"
    bundle = (
        bundle_path.read_text(encoding="utf-8")
        if bundle_path.is_file()
        else "window.AtlasThree=null;"
    )
    html = html.replace("__THREE_BUNDLE__", bundle)
    html = html.replace("__PAYLOAD__", payload)
    # Keep the data substitutions explicit and HTML-escaped.
    html = html.replace("__GATE__", escape(str(scene_data["gate"])))
    html = html.replace("__REPORTING__", str(scene_data["reporting"]))
    html = html.replace("__CONSENSUS__", escape(str(scene_data["consensus"])))
    html = html.replace("__CONFIDENCE__", f"{scene_data['confidence']:.1%}")
    html = html.replace(
        "__ACI_RECOMMENDATION__", escape(str(scene_data["chief"]["recommendation"]))
    )
    html = html.replace("__ACI_STATUS__", escape(str(scene_data["chief"]["status"])))
    html = html.replace("__ACI_STRENGTH__", f"{scene_data['chief']['evidence_strength']:.1%}")
    html = html.replace("__VETOES__", str(scene_data["counts"]["VETO"]))
    html = html.replace("__CORE_STATE__", escape(str(scene_data["core_state"])))
    # Streamlit 1.67 supports trusted HTML strings in st.iframe and executes
    # their inline scripts inside the isolated iframe. The HTML is generated
    # locally from fixed templates and validated scan payloads.
    st.iframe(html, height=710)
