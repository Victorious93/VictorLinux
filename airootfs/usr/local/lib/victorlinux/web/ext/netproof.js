// Offline proof tab: polls /api/netproof/state (read-only) while the tab is open.
(()=>{const T=(s)=>$("t-netproof").classList.contains("on");
const TITLE={internet:"Internet",mesh:"Victorious Mesh (tailscale)",lan:"Local network"};
function tm(t){return t?new Date(t*1000).toLocaleTimeString([],{hour12:false}):"–"}
function dur(s){if(s==null)return"?";const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return h?h+"h "+m+"m":m+"m "+Math.floor(s%60)+"s"}
function dest(r){return r.port==null?r.addr:r.addr+":"+r.port}
function table(head,rows){if(!rows.length)return'<p class="mut">None.</p>';
 return'<div class="table-wrap"><table><thead><tr>'+head.map(h=>"<th>"+esc(h)+"</th>").join("")+"</tr></thead><tbody>"+rows.map(r=>"<tr>"+r.map(c=>"<td>"+esc(String(c))+"</td>").join("")+"</tr>").join("")+"</tbody></table></div>"}
function outRows(rs){return rs.map(r=>[dest(r),r.proto,r.service||"",(r.programs.length?r.programs.join(", "):"not captured")+(r.program_note?" ("+r.program_note+")":""),r.user,r.iface,r.count,tm(r.first_seen),tm(r.last_seen)])}
function inRows(rs){return rs.map(r=>[r.addr,r.proto+"/"+r.port,r.service||"",r.iface,r.count,tm(r.first_seen),tm(r.last_seen)])}
function render(s){
 const v=$("npVerdict");v.className="npv "+(s.status==="ok"?s.verdict:"unknown");
 $("npHead").textContent=s.headline||"…";$("npMsg").textContent=s.message||"";
 $("npBadge").textContent=s.status==="ok"?"● Measuring · up "+dur(s.since_boot_s):"● Not measuring";
 const w=[];if(s.status!=="ok")w.push(["bad",s.message]);
 (s.resets||[]).forEach(r=>w.push(["warn",tm(r.at)+": "+r.note]));
 if(s.not_itemised)w.push(["warn",s.not_itemised+" outbound connection(s) were counted but could not be itemised."]);
 $("npWarn").innerHTML=w.map(x=>'<div class="banner '+x[0]+'"><span>'+esc(x[1])+"</span></div>").join("");
 const t=s.totals||{};
 $("npInet").textContent=s.status==="ok"?t.internet:"–";$("npLan").textContent=s.status==="ok"?t.lan:"–";
 $("npMesh").textContent=s.status==="ok"?t.mesh:"–";$("npIn").textContent=s.status==="ok"?t.inbound_all:"–";
 let h="";
 if(s.status==="ok"){
  ["internet","mesh","lan"].forEach(g=>{const n=t[g];h+='<div class="card"><h2>Outbound: '+esc(TITLE[g])+"<small>"+n+" connection attempt"+(n===1?"":"s")+"</small></h2>"+table(["Destination","Proto","Service","Program","User","Via","Count","First","Last"],outRows(s.outbound[g]))+"</div>"});
  const inn=["internet","mesh","lan"].filter(g=>s.inbound[g].length);
  h+='<div class="card"><h2>Inbound: other devices reaching this PC<small>'+t.inbound_all+" new connection"+(t.inbound_all===1?"":"s")+" · kept apart from the outbound count</small></h2>"
   +(inn.length?inn.map(g=>"<h3>From "+esc(TITLE[g].toLowerCase())+"</h3>"+table(["From","To port","Service","Via","Count","First","Last"],inRows(s.inbound[g]))).join(""):'<p class="mut">None.</p>')+"</div>";
 }
 $("npTables").innerHTML=h;
 $("npNotes").innerHTML=(s.caveats||[]).map(c=>"<li>"+esc(c)+"</li>").join("");
}
async function load(){const j=await api("/api/netproof/state");if(j.error){render({status:"unavailable",headline:"Not measuring",message:j.error,caveats:[]});return}render(j)}
setInterval(()=>{if(T()&&!document.hidden)load()},3000);
victorExt.on("netproof",load);})();
