// Continuity tab (Victorious Continuity Phase 1). Uses the Control Center helpers ($, api, res, toast, esc, busy).
(()=>{let J=null;
const DIR={phone_to_pc:"Phone to PC",pc_to_phone:"PC to phone",phone_to_phone:"Phone to phone"};
const TS=ms=>ms?new Date(ms).toLocaleString():"—";
const peer=r=>`${esc(r.peer_name||r.peer_id||"—")}${r.peer_name&&r.peer_id?`<div class="mut"><code>${esc(r.peer_id)}</code></div>`:""}`;
const dir=d=>esc(DIR[d]||d||"—"),cap=c=>esc(c||"—");
function offline(){return !J||!J.coordinator_running}
async function load(){const j=await api("/api/continuity");if(j.error&&j.coordinator_running===undefined){$("ctStatus").textContent=j.error;return}J=j;
 const on=!!j.continuity_sharing&&!offline();
 $("ctBadge").textContent=offline()?"● Coordinator off":on?"● Sharing on":"● Sharing off";
 $("ctShareState").textContent=on?"Sharing on":"Sharing off";$("ctShareState").className="pill "+(on?"ok":"mut");
 $("ctShareOn").disabled=offline()||on;$("ctShareOff").disabled=offline()||!on;$("ctGrant").disabled=offline();
 const w=[];if(offline())w.push(j.message||"The fleet coordinator is not running.");
 else if(!on)w.push("Continuity sharing is off. Every Continuity request is refused; the PC works standalone.");
 $("ctWarn").innerHTML=w.map(x=>`<div class="banner warn"><span>${esc(x)}</span></div>`).join("");
 $("ctStatus").textContent=offline()?"Coordinator not running.":`${(j.peers||[]).length} paired peer(s) · ${(j.grants||[]).filter(g=>!g.expired).length} active grant(s)`;
 const sel=$("ctPeer"),prev=sel.value,peers=j.peers||[];
 sel.innerHTML=peers.length?peers.map(p=>`<option value="${esc(p.id)}">${esc(p.name||p.id)} (${esc(p.id)})${p.connected?"":" · offline"}</option>`).join(""):'<option value="">No paired peers</option>';
 if(peers.some(p=>p.id===prev))sel.value=prev;
 grants();requests();decisions()}
function grants(){const rows=(J&&J.grants)||[];
 $("ctGrants").innerHTML=rows.length?"<tr><th>Peer</th><th>Direction</th><th>Capability</th><th>Expires</th><th>Status</th><th></th></tr>"+rows.map(g=>
  `<tr data-grant="${esc(g.id)}" data-peer="${esc(g.peer_id)}"><td>${peer(g)}</td><td>${dir(g.direction)}</td><td>${cap(g.capability)}</td><td>${TS(g.expires_at_ms)}</td><td>${g.expired?'<span class="pill bad">expired</span>':'<span class="pill ok">active</span>'}</td><td><button class="b d" data-ct="revoke" data-id="${esc(g.id)}">Revoke</button> <button class="b d" data-ct="revoke-peer" data-id="${esc(g.peer_id)}">Revoke peer</button></td></tr>`).join(""):'<tr><td class="mut">No directional grants. Pairing alone gives no Continuity access.</td></tr>'}
function requests(){const rows=((J&&J.requests)||[]).filter(r=>r.state==="pending"||r.state==="accepted");
 $("ctRequests").innerHTML=rows.length?"<tr><th>Request</th><th>Peer</th><th>Direction</th><th>Capability</th><th>State</th></tr>"+rows.map(r=>
  `<tr><td><code>${esc(r.request_id)}</code></td><td>${peer(r)}</td><td>${dir(r.direction)}</td><td>${cap(r.capability)}</td><td>${esc(r.state)}</td></tr>`).join(""):'<tr><td class="mut">No outstanding Continuity requests.</td></tr>'}
function decisions(){const rows=(J&&J.decisions)||[];
 const pill=d=>d==="allow"?"ok":d==="revoke"||d==="expire"?"warn":"bad";
 $("ctDecisions").innerHTML=rows.length?"<tr><th>Time</th><th>Peer</th><th>Direction</th><th>Capability</th><th>Decision</th><th>Reason</th></tr>"+rows.map(d=>
  `<tr><td>${TS(d.at_ms)}</td><td>${d.peer_id?peer(d):"—"}</td><td>${dir(d.direction)}</td><td>${cap(d.capability)}</td><td><span class="pill ${pill(d.decision)}">${esc(d.decision)}</span></td><td>${esc(d.reason||"")}</td></tr>`).join(""):'<tr><td class="mut">No Continuity decisions yet.</td></tr>'}
async function share(on){const j=await api("/api/continuity/sharing",{enabled:on});if(res(j))await load()}
$("ctShareOn").onclick=()=>share(true);
$("ctShareOff").onclick=()=>share(false);
$("ctRefresh").onclick=()=>load();
$("ctGrant").onclick=async()=>{const n=+$("ctTtl").value,unit=+$("ctUnit").value;$("ctGrantErr").textContent="";
 const body={peer_id:$("ctPeer").value,direction:$("ctDir").value,capability:$("ctCap").value};
 if(Number.isFinite(n)&&n>0)body.ttl_s=Math.round(n*unit);
 const j=await api("/api/continuity/grants",body);
 if(j.error){$("ctGrantErr").textContent=j.error;toast(j.error,"bad");return}
 res(j);await load()};
$("ctGrants").onclick=e=>{const b=e.target.closest("[data-ct]");if(!b)return;const a=b.dataset.ct,id=b.dataset.id;
 if(a==="revoke"){if(!confirm("Revoke this grant? Its outstanding requests are cancelled."))return;
  (async()=>{if(res(await api("/api/continuity/grants/revoke",{grant_id:id})))load()})()}
 if(a==="revoke-peer"){if(!confirm("Revoke all Continuity grants for this peer? Its outstanding requests are cancelled. Other peers keep their grants."))return;
  (async()=>{if(res(await api("/api/continuity/peers/revoke",{peer_id:id})))load()})()}};
victorExt.on("continuity",load);})();
