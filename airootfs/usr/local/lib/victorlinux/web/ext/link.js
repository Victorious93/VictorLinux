// Linked devices tab (Model Link). Uses the Control Center helpers ($, api, res, toast, esc, busy).
(()=>{let J=null,edit=null;const TS=s=>s?new Date(s*1000).toLocaleString():"never";
const scopeTxt={private:"Mesh or LAN (HTTPS)",mesh:"Mesh only"};
function models(p){return p.models==="*"?"all models":p.models.length?p.models.map(esc).join(", "):'<span class="pill bad">none</span>'}
async function load(){const j=await api("/api/link");if(j.error)return;J=j;const linked=j.devices.filter(d=>d.linked).length;
 $("lkBadge").textContent=`● ${linked} linked`;
 const w=[],g=j.gateway;if(!g.remote)w.push(["warn","Remote access is off, so no phone can reach this PC. Turn it on in Server & Access."]);
 else if(!g.tls&&g.bind_kind!=="mesh")w.push(["warn","The gateway has no HTTPS. Linked phones can then connect only over Victorious Mesh. Turn on TLS in Server & Access for LAN use."]);
 if(g.bind_kind==="public"||g.bind_kind==="all")w.push(["warn","The gateway listens on "+(g.bind_kind==="all"?"every network":"a public address")+". Linked phones are still refused from public addresses, but binding to the Mesh or LAN address is safer."]);
 $("lkWarn").innerHTML=w.map(x=>`<div class="banner ${x[0]}"><span>${esc(x[1])}</span></div>`).join("");
 $("lkTable").innerHTML=j.devices.length?"<tr><th>Device</th><th>Models</th><th>Connect from</th><th>Limit</th><th>24 h</th><th>Last seen</th><th></th></tr>"+j.devices.map(d=>{const p=d.policy;
  const st=!d.linked?' <span class="pill warn">not limited</span>':p.paused?' <span class="pill warn">paused</span>':d.loaded_allowed===false?' <span class="pill warn">current model not allowed</span>':"";
  const act=!d.linked?`<button class="b" data-lk="link" data-id="${esc(d.id)}">Apply limits</button>`:
   `<button class="b s" data-lk="edit" data-id="${esc(d.id)}">Edit</button><button class="b s" data-lk="${p.paused?"resume":"pause"}" data-id="${esc(d.id)}">${p.paused?"Resume":"Pause"}</button>`;
  return `<tr><td>${esc(d.name)}${d.expired?' <span class="pill bad">expired</span>':""}${st}<div class="mut"><code>${esc(d.id)}</code></div></td><td>${d.linked?models(p):"everything the key allows"}</td><td>${d.linked?esc(scopeTxt[p.scope]||p.scope):"any"}${d.last_network?`<div class="mut">last: ${esc(d.last_network)}</div>`:""}</td><td>${d.rpm?d.rpm+"/min":"none"}</td><td>${d.usage.last_24h}${d.usage.errors_24h?` <span class="pill warn">${d.usage.errors_24h} refused or failed</span>`:""}</td><td>${TS(d.usage.last)}</td><td>${act}<button class="b d" data-lk="revoke" data-id="${esc(d.id)}">Revoke</button></td></tr>`}).join(""):'<tr><td class="mut">No linked devices yet. Pair a phone in Server &amp; Access.</td></tr>';
 $("lkLoaded").innerHTML=j.loaded_model?`Model running now: <b>${esc(j.loaded_model)}</b>. Phones can use only the running model, and only if it is on their list. They cannot switch models.`:"No model is running. Start one on the Dashboard."}
function openEdit(id){const d=J.devices.find(x=>x.id===id);if(!d||!d.policy)return;edit=d;$("lkEditName").textContent=d.name;const p=d.policy,all=p.models==="*";
 $("lkAll").checked=all;const names=[...new Set([...J.models,...(all?[]:p.models)])];
 $("lkModels").innerHTML=names.length?names.map(n=>`<label><input type="checkbox" data-m="${esc(n)}"${all||p.models.includes(n)?" checked":""}${all?" disabled":""}> ${esc(n)}</label>`).join(""):'<span class="mut">No models found on this PC.</span>';
 $("lkScope").value=p.scope;$("lkRpm").value=d.rpm||0;$("lkEdit").hidden=false;$("lkEdit").scrollIntoView({block:"nearest"})}
$("lkAll").onchange=()=>document.querySelectorAll("#lkModels input").forEach(c=>{c.disabled=$("lkAll").checked;if($("lkAll").checked)c.checked=true});
$("lkCancel").onclick=()=>{$("lkEdit").hidden=true;edit=null};
$("lkSave").onclick=()=>busy($("lkSave"),async()=>{if(!edit)return;const m=$("lkAll").checked?"*":[...document.querySelectorAll("#lkModels input:checked")].map(c=>c.dataset.m);
 if(res(await api("/api/link",{action:"set",id:edit.id,models:m,scope:$("lkScope").value,rpm:+$("lkRpm").value||0}))){$("lkEdit").hidden=true;edit=null;load()}});
$("lkTable").onclick=e=>{const b=e.target.closest("[data-lk]");if(!b)return;const a=b.dataset.lk,id=b.dataset.id;
 if(a==="edit")return openEdit(id);
 if(a==="revoke"&&!confirm("Revoke this device? Its key stops working immediately. Pair it again to link it back."))return;
 busy(b,async()=>{if(res(await api("/api/link",{action:a,id})))load()})};
victorExt.on("link",load);})();
