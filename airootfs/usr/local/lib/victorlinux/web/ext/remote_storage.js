// Remote storage card, shown inside the Storage tab. Uses the Control Center helpers ($, api, res, toast, esc, busy).
(()=>{let J=null;
const card=$("rsCard");if(!card)return;
const st=$("t-storage");if(st&&card.parentNode!==st)st.appendChild(card);
const FIELDS={smb:["host","port","share","path","user","domain","pass"],nfs:["host","port","share"],
 sshfs:["host","port","path","user","pass","key"],webdav:["url","user","pass"],cloud:["type","path","opts","secrets"]};
function pairs(t){const o={};for(const line of (t||"").split("\n")){const i=line.indexOf("=");if(i>0)o[line.slice(0,i).trim()]=line.slice(i+1).trim()}return o}
function fields(){const p=$("rsProto").value;document.querySelectorAll("[data-rs]").forEach(d=>{d.hidden=!FIELDS[p].includes(d.dataset.rs)});
 $("rsShareLabel").textContent=p==="nfs"?"Export path (starts with /)":"Share name";preview()}
function preview(){const p=$("rsProto").value,h=$("rsHost").value.trim();let a="";
 if(p==="smb")a="//"+h+"/"+$("rsShare").value.trim()+($("rsPath").value.trim()?"/"+$("rsPath").value.trim():"");
 else if(p==="nfs")a=h+":"+$("rsShare").value.trim();
 else if(p==="sshfs")a=$("rsUser").value.trim()+"@"+h+":/"+$("rsPath").value.trim();
 else if(p==="webdav")a=$("rsUrl").value.trim();else a=$("rsType").value+":"+$("rsPath").value.trim();
 $("rsPreview").textContent=a.replace(/^\/\/$|^:$/,"")?"Will connect to: "+a:""}
function render(){const on=!!(J&&J.enabled);
 $("rsState").textContent=on?"Remote storage on":"Remote storage off";$("rsState").className="pill "+(on?"ok":"mut");
 $("rsOn").hidden=on;$("rsOff").hidden=!on;$("rsBody").hidden=!on;
 $("rsMsg").textContent=(J&&J.message&&(!on||J.available_state===false))?J.message:"";
 if(J&&J.privacy)$("rsPrivacy").textContent=J.privacy;
 if(J&&J.rclone_types&&!$("rsType").options.length)$("rsType").innerHTML=J.rclone_types.map(t=>`<option value="${esc(t)}">${esc(t)}</option>`).join("");
 const rows=(J&&J.remotes)||[];
 $("rsTable").innerHTML=rows.length?"<tr><th>Name</th><th>Protocol</th><th>Address</th><th>Used for</th><th>Status</th><th></th></tr>"+rows.map(r=>
  `<tr data-remote="${esc(r.id)}"><td>${esc(r.name)}</td><td>${esc(r.protocol)}</td><td><code>${esc(r.address)}</code>${r.has_credentials?'<div class="mut">credentials saved (owner-only)</div>':""}</td><td>${esc((r.roles||[]).join(", ")||"—")}${r.readonly?' <span class="mut">read-only</span>':""}</td><td><span class="pill ${r.state==="connected"?"ok":r.state==="unavailable"?"bad":"mut"}">${esc(r.state)}</span>${r.message?`<div class="mut">${esc(r.message)}</div>`:""}${r.mountpoint?`<div class="mut"><code>${esc(r.mountpoint)}</code></div>`:""}</td><td>${r.mounted?`<button class="b s" data-rs-act="disconnect" data-id="${esc(r.id)}">Disconnect</button>`:`<button class="b s" data-rs-act="connect" data-id="${esc(r.id)}" data-addr="${esc(r.address)}"${r.state==="unavailable"||!on?" disabled":""}>Connect</button>`} <button class="b d" data-rs-act="remove" data-id="${esc(r.id)}">Remove</button></td></tr>`).join(""):'<tr><td class="mut">No remotes yet.</td></tr>'}
async function load(){J=await api("/api/remote-storage");if(J.error&&J.enabled===undefined){$("rsMsg").textContent=J.error;return}render()}
$("rsProto").onchange=fields;card.addEventListener("input",e=>{if(e.target.id!=="rsPass")preview()});
$("rsRefresh").onclick=load;
$("rsOn").onclick=e=>busy(e.target,async()=>{if(res(await api("/api/remote-storage/enable",{enabled:true})))await load()});
$("rsOff").onclick=e=>busy(e.target,async()=>{if(res(await api("/api/remote-storage/enable",{enabled:false})))await load()});
$("rsAdd").onclick=e=>busy(e.target,async()=>{const p=$("rsProto").value;
 const b={protocol:p,name:$("rsName").value.trim(),readonly:$("rsRo").checked,roles:[...document.querySelectorAll(".rsRole:checked")].map(c=>c.value),confirm_save_credentials:$("rsConfirmCreds").checked};
 if(FIELDS[p].includes("host"))b.host=$("rsHost").value.trim();
 if(FIELDS[p].includes("port")&&$("rsPort").value.trim())b.port=$("rsPort").value.trim();
 if(FIELDS[p].includes("share"))b.share=$("rsShare").value.trim();
 if(FIELDS[p].includes("path"))b.path=$("rsPath").value.trim();
 if(FIELDS[p].includes("url"))b.url=$("rsUrl").value.trim();
 if(FIELDS[p].includes("type"))b.rclone_type=$("rsType").value;
 if(FIELDS[p].includes("opts"))b.options=pairs($("rsOpts").value);
 if(FIELDS[p].includes("user"))b.username=$("rsUser").value.trim();
 if(FIELDS[p].includes("domain")&&$("rsDomain").value.trim())b.domain=$("rsDomain").value.trim();
 if(FIELDS[p].includes("pass")&&$("rsPass").value)b.password=$("rsPass").value;
 if(FIELDS[p].includes("key")&&$("rsKey").value.trim())b.private_key=$("rsKey").value;
 if(FIELDS[p].includes("secrets")&&$("rsSecrets").value.trim())b.secrets=pairs($("rsSecrets").value);
 const j=await api("/api/remote-storage/add",b);
 $("rsPass").value="";$("rsKey").value="";$("rsSecrets").value="";          // never keep secrets in the page
 if(res(j,undefined)){J=j;render()}});
$("rsTable").onclick=e=>{const btn=e.target.closest("button[data-rs-act]");if(!btn)return;const id=btn.dataset.id,act=btn.dataset.rsAct;
 if(act==="connect"&&!confirm("Connect to "+btn.dataset.addr+"?"))return;
 if(act==="remove"&&!confirm("Remove this remote and delete its saved credentials?"))return;
 busy(btn,async()=>{const body=act==="connect"?{id,confirm:true}:{id};const j=await api("/api/remote-storage/"+act,body);if(res(j,undefined)){J=j;render()}})};
fields();load();
})();
