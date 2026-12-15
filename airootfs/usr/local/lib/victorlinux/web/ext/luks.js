// Encrypted drives tab: unlock an existing LUKS drive (passphrase or key file), see what is inside, lock it again.
// The passphrase field is cleared as soon as it is sent; it is never kept, logged or put in a URL.
(()=>{
let drives=[];
async function load(){const j=await api("/api/luks/state");if(j.error){$("lxTable").innerHTML='<tr><td class="bad">'+esc(j.error)+"</td></tr>";return}
 drives=j.drives;const open=drives.filter(d=>d.unlocked).length;
 $("lxBadge").textContent=drives.length?("● "+open+" of "+drives.length+" unlocked"):"● None found";
 $("lxTable").innerHTML=drives.length?"<tr><th>Drive</th><th>Size</th><th>Model / serial</th><th>State</th><th></th></tr>"+drives.map(d=>{
  const st=d.unlocked?(d.inner?("unlocked: "+esc(d.inner.fstype)+(d.inner.label?" "+esc(d.inner.label):"")+" at "+esc(d.inner.mountpoint||"not mounted")+(d.inner.mounted_ro?" (read-only)":"")):"unlocked"):"locked";
  const btn=d.unlocked?(d.ours?'<button class="b s" data-lock="'+esc(d.uuid)+'">Lock</button>':'<span class="mut">unlocked by another tool</span>'):"";
  return "<tr><td>"+esc(d.path)+" "+esc(d.label||"")+"</td><td>"+G(d.size)+"</td><td>"+esc(d.model||"")+" "+esc(d.serial||"")+"</td><td>"+st+"</td><td>"+btn+"</td></tr>"}).join(""):'<tr><td class="mut">No LUKS drives found. Plug one in; it will appear here.</td></tr>';
 $("lxDrive").innerHTML=drives.filter(d=>!d.unlocked).map(d=>'<option value="'+esc(d.uuid)+'">'+esc(d.label||d.path)+" · "+G(d.size)+" ("+esc(d.path)+")</option>").join("");
 $("lxGo").disabled=!$("lxDrive").options.length}
$("lxGo").onclick=()=>busy($("lxGo"),async()=>{const uuid=$("lxDrive").value,pass=$("lxPass").value,key=$("lxKey").value.trim();
 if(!uuid){toast("Choose a drive first","warn");return}
 if(!pass&&!key){toast("Enter the passphrase or a key file path","warn");return}
 if(pass&&key){toast("Use either the passphrase or a key file, not both","warn");return}
 $("lxPass").value="";
 const j=await api("/api/luks/unlock",{uuid,passphrase:pass,keyfile:key,readonly:$("lxRo").checked});
 if(res(j)){$("lxKey").value="";if(typeof loadStorage==="function")loadStorage()}load()});
$("lxTable").onclick=e=>{const b=e.target.closest("button[data-lock]");if(!b)return;busy(b,async()=>{if(res(await api("/api/luks/lock",{uuid:b.dataset.lock}))){if(typeof loadStorage==="function")loadStorage()}load()})};
victorExt.on("luks",load);})();
