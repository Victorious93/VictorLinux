// Phone Boost tab (compute offload v1). Uses the Control Center helpers ($, api, res, toast, esc, busy).
(()=>{let J=null,edit=null;
const TR={loopback:"local tunnel",mesh:"Victorious Mesh",private:"LAN (pinned HTTPS)"};
function row(id){return ((J&&J.devices)||[]).find(d=>d.id===id)}
async function load(check){const j=await api("/api/phone-boost"+(check?"?check=1":""));if(j.error&&j.enabled===undefined){$("pbStatus").textContent=j.error;return}J=j;
 const on=!!j.enabled;
 $("pbBadge").textContent=!j.coordinator_running?"● Coordinator off":j.active?"● Phone selected":on?"● On":"● Off";
 $("pbState").textContent=on?"On":"Off";$("pbState").className="pill "+(on?"ok":"mut");
 $("pbOn").disabled=on;$("pbOff").disabled=!on;
 const w=[];if(!j.coordinator_running)w.push(j.message||"The fleet coordinator is not running.");
 if(!on)w.push("Phone Boost is off. Prompts stay on this PC.");
 if(!j.storage)w.push("No storage is set up, so Phone Boost settings cannot be saved. Choose storage on the Storage tab.");
 $("pbWarn").innerHTML=w.map(x=>`<div class="banner warn"><span>${esc(x)}</span></div>`).join("");
 const sel=j.selected?row(j.selected):null;
 $("pbStatus").textContent=`${(j.devices||[]).filter(d=>d.paired).length} paired phone(s) · ${(j.devices||[]).filter(d=>d.opt_in).length} opted in · selected: ${sel?(sel.name||sel.id):"none (this PC)"}. ${j.primary||""}`;
 table();$("pbAsk").disabled=!j.active}
function table(){const rows=(J&&J.devices)||[];
 $("pbTable").innerHTML=rows.length?"<tr><th>Phone</th><th>Address</th><th>Model</th><th>Opt-in</th><th>Status</th><th></th></tr>"+rows.map(d=>{
  const pr=d.probe;let st=d.selected?'<span class="pill ok">selected</span>':d.opt_in?'<span class="pill mut">opted in</span>':'<span class="pill mut">not opted in</span>';
  if(!d.paired)st+=' <span class="pill bad">not paired</span>';else if(!d.connected)st+=' <span class="pill warn">fleet offline</span>';
  if(pr)st+=pr.reachable?(pr.model_listed===false?` <span class="pill warn">${esc(pr.detail)}</span>`:' <span class="pill ok">reachable</span>'):` <span class="pill bad">unreachable: ${esc(pr.detail)}</span>`;
  const addr=d.endpoint?`${esc(d.endpoint)}<div class="mut">${esc(TR[d.transport]||d.transport||"")}${d.tls?" · pinned":""}${d.has_api_key?" · key stored":""}</div>`:'<span class="mut">not set</span>';
  let act=d.paired?`<button class="b s" data-pb="edit" data-id="${esc(d.id)}">Set up</button>`:"";
  if(d.configured&&d.opt_in&&!d.selected&&d.paired)act+=` <button class="b" data-pb="select" data-id="${esc(d.id)}">Select</button>`;
  if(d.configured)act+=` <button class="b s" data-pb="check" data-id="${esc(d.id)}">Check</button> <button class="b d" data-pb="remove" data-id="${esc(d.id)}">Remove</button>`;
  return `<tr data-phone="${esc(d.id)}"><td>${esc(d.name||d.id)}<div class="mut"><code>${esc(d.id)}</code></div></td><td>${addr}</td><td>${d.model?esc(d.model):'<span class="mut">none</span>'}</td><td>${d.opt_in?"yes":"no"}</td><td>${st}</td><td>${act}</td></tr>`}).join(""):'<tr><td class="mut">No paired phones. Pair a phone on the Fleet tab.</td></tr>'}
async function turn(on){if(res(await api("/api/phone-boost/enable",{enabled:on})))load()}
$("pbOn").onclick=()=>turn(true);$("pbOff").onclick=()=>turn(false);
$("pbRefresh").onclick=()=>load();$("pbCheckAll").onclick=()=>load(true);
$("pbTable").onclick=async e=>{const b=e.target.closest("[data-pb]");if(!b)return;const a=b.dataset.pb,id=b.dataset.id,d=row(id)||{};
 if(a==="edit"){edit=id;$("pbEditName").textContent=d.name||id;$("pbEndpoint").value=d.endpoint||"";$("pbPin").value=d.pin_sha256||"";$("pbModel").value=d.model||"";$("pbKey").value="";$("pbOptIn").checked=!!d.opt_in;$("pbEditErr").textContent="";$("pbEdit").hidden=false;$("pbEndpoint").focus()}
 if(a==="select"){if(res(await api("/api/phone-boost/select",{id})))load()}
 if(a==="check"){const j=await api("/api/phone-boost/check",{id});if(j.error){toast(j.error,"bad");return}await load();const r=document.querySelector(`#pbTable tr[data-phone="${CSS.escape(id)}"] td:nth-child(5)`);if(r)r.insertAdjacentHTML("beforeend",j.reachable?(j.model_listed===false?` <span class="pill warn">${esc(j.detail)}</span>`:' <span class="pill ok">reachable</span>'):` <span class="pill bad">unreachable: ${esc(j.detail)}</span>`)}
 if(a==="remove"){if(!confirm("Remove Phone Boost settings and the stored key for this phone? The phone stays paired."))return;if(res(await api("/api/phone-boost/remove",{id})))load()}};
$("pbCancel").onclick=()=>{$("pbEdit").hidden=true;edit=null};
$("pbSave").onclick=async()=>{if(!edit)return;const body={id:edit,endpoint:$("pbEndpoint").value,pin_sha256:$("pbPin").value,model:$("pbModel").value,opt_in:$("pbOptIn").checked};
 if($("pbKey").value)body.api_key=$("pbKey").value;
 const j=await api("/api/phone-boost/device",body);$("pbKey").value="";
 if(j.error){$("pbEditErr").textContent=j.error;toast(j.error,"bad");return}
 res(j);$("pbEdit").hidden=true;edit=null;load()};
$("pbUnselect").onclick=async()=>{if(res(await api("/api/phone-boost/select",{id:null})))load()};
$("pbAsk").onclick=async()=>{const j=await api("/api/phone-boost/ask",{prompt:$("pbPrompt").value});
 $("pbAnswer").textContent=j.error?j.error:`${j.text}\n\n(answered by phone ${j.phone}, model ${j.model}, ${j.elapsed_ms} ms)`;
 if(j.error)toast(j.error,"bad")};
victorExt.on("phone_boost",()=>load());})();
