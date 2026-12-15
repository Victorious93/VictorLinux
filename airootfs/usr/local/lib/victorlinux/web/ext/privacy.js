// Privacy tab: honest since-boot counts. Loopback is omitted. LAN, mesh, and fleet are not internet.
(()=>{
const ORDER=[["internet","Internet"],["lan","Local network"],["mesh","Mesh"],["fleet","Fleet"],["inbound","Inbound"]];
function cell(v){return v==null||v===""?"—":esc(String(v))}
function rows(list){
 if(!list.length)return "<p class=mut>None since boot.</p>";
 const shown=list.slice(0,200);
 const more=list.length>shown.length?`<p class="mut">Showing 200 of ${list.length}.</p>`:"";
 const body=shown.map(e=>"<tr><td>"+[e.peer,e.protocol,e.port,e.user,e.program,e.first_seen,e.last_seen].map(cell).join("</td><td>")+"</td></tr>").join("");
 return `<div class="table-wrap"><table><tr><th>Destination</th><th>Protocol</th><th>Port</th><th>User</th><th>Program</th><th>First seen</th><th>Last seen</th></tr>${body}</table></div>${more}`}
function tile(id,state,value,sub){const t=$(id);if(!t)return;t.dataset.state=state;t.querySelector(".v").textContent=value;t.querySelector(".sub").textContent=sub}
async function load(){
 const j=await api("/api/privacy");
 if(!j||j.error){$("pvTitle").textContent="Proof is unavailable.";$("pvBadge").textContent="Not proven";$("pvLead").textContent=j&&j.error?j.error:"The Control Center could not read the proof.";return}
 const unknown=j.verdict==="unknown";
 $("pvTitle").textContent=j.verdict_text||"Offline is not proven yet.";
 $("pvLead").textContent=j.monitor_detail||"";
 $("pvBadge").textContent=j.verdict==="offline"?"No internet":j.verdict==="local-only"?"Local only":j.verdict==="internet"?"Internet seen":"Not proven";
 const c=j.counts||{};
 const pub=j.public_inbound||0;
 tile("pvInternet",unknown?"warn":c.internet>0||pub>0?"bad":"ok",unknown?"—":String(c.internet||0),pub?`outbound · ${pub} public inbound`:"outbound");
 tile("pvLan",unknown?"warn":c.lan>0?"warn":"ok",unknown?"—":String(c.lan||0),"LAN and link-local");
 tile("pvMesh",unknown?"warn":c.mesh>0?"warn":"ok",unknown?"—":String(c.mesh||0),"Tailscale ranges");
 tile("pvInbound",unknown?"warn":pub>0?"bad":c.inbound>0?"warn":"ok",unknown?"—":String(c.inbound||0),pub?"includes public addresses":"new attempts");
 $("pvTables").innerHTML=ORDER.map(([k,label])=>{const n=(j.groups&&j.groups[k]||[]).length;return `<div class="card"><h2>${esc(label)} <span class="mut">${n}</span></h2>${rows(j.groups&&j.groups[k]||[])}</div>`}).join("");
 $("pvLimits").innerHTML=(j.limits||[]).map(x=>`<li>${esc(x)}</li>`).join("");
}
let armed=false;
function arm(){load();if(!armed){armed=true;setInterval(()=>{const s=$("t-privacy");if(s&&s.classList.contains("on"))load()},5000)}}
$("pvRefresh").onclick=()=>busy($("pvRefresh"),load);
victorExt.on("privacy",arm);
})();
