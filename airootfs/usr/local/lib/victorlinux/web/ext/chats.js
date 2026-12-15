// Chat tab: encrypted persistent chats, plus pictures for a local multimodal model.
// Uses the Control Center helpers ($, api, res, toast, esc, busy). Nothing is downloaded.
(function(){let cur=null,pending=[];
const IMG=/^data:image\/(png|jpe?g|webp|gif);base64,[A-Za-z0-9+/=]+$/;
function safeImg(u){return typeof u==="string"&&IMG.test(u)?u:""}
function msgBody(m){const text=typeof m.content==="string"?m.content:"";const imgs=(m.images||[]).map(safeImg).filter(Boolean).map(u=>`<img alt="Attached image" src="${esc(u)}">`).join("");return `${esc(text)}${imgs}`}
function draw(c){cur=c;$("chTitle").textContent=c?c.title:"New chat";$("chLog").innerHTML=c&&c.messages.length?c.messages.map(m=>`<div class="msg ${m.role==="user"?"user":"assistant"}">${msgBody(m)}</div>`).join(""):`<p class="mut">No messages yet.</p>`;$("chLog").scrollTop=1e9}
function paint(){$("chPreviews").innerHTML=pending.map((u,i)=>`<span class="ch-thumb"><img alt="Image ${i+1} to send" src="${esc(safeImg(u))}"><button type="button" class="b s" data-rm="${i}">Remove</button></span>`).join("")}
function addFile(file){if(!file||!/^image\/(png|jpeg|webp|gif)$/.test(file.type)){toast("Attach a PNG, JPEG, WEBP or GIF.","bad");return}if(file.size>8*1024*1024){toast("Each image must be at most 8 MiB.","bad");return}if(pending.length>=4){toast("At most 4 images per message.","bad");return}const r=new FileReader();r.onload=()=>{pending.push(String(r.result));paint()};r.readAsDataURL(file)}
async function list(){const j=await api("/api/chats/list");if(j.error)return;$("chList").innerHTML=j.chats.length?j.chats.map(c=>`<button class="b s" data-chat="${esc(c.id)}">${esc(c.title)} <span class="mut">(${c.messages})</span></button>`).join(""):`<p class="mut">No saved chats.</p>`;if(j.damaged)toast(j.damaged+" chat file(s) could not be opened","warn")}
async function load(){const s=await api("/api/chats/state");if(s.error){$("chWarn").innerHTML=`<div class="banner warn"><span>${esc(s.error)}</span></div>`;return}
 const visionNote=s.model_running&&!s.vision?`<div class="banner warn"><span>${esc(s.vision_note||"This model has no vision support.")}</span></div>`:(s.model_running&&s.vision?`<div class="banner ok"><span>${esc(s.vision_note||"Vision is on. You can attach or paste an image.")}</span></div>`:"");
 $("chWarn").innerHTML=(!s.available?`<div class="banner bad"><span>Encryption library missing: chats cannot be saved. Nothing is stored unencrypted.</span></div>`:"")+(s.warning?`<div class="banner warn"><span>${esc(s.warning)}</span></div>`:"")+(!s.model_running?`<div class="banner warn"><span>No model is running. You can read saved chats; start a model on the Dashboard to send messages.</span></div>`:"")+visionNote;
 $("chBadge").textContent=s.unlocked?"● Unlocked":s.exists?"● Locked":"● Not set up";$("chBadge").className="hero-badge "+(s.unlocked?"ok":"");
 $("chSetup").hidden=s.exists||!s.available;$("chUnlock").hidden=!s.exists||s.unlocked;$("chMain").hidden=!s.unlocked;
 if(s.unlocked){if(s.settings){$("chSys").value=s.settings.system_prompt;$("chTemp").value=s.settings.temperature;$("chMax").value=s.settings.max_tokens;$("chAuto").value=s.settings.auto_lock_minutes}list()}}
$("chList").addEventListener("click",async e=>{const x=e.target.closest("[data-chat]");if(!x)return;const c=await api("/api/chats/get?id="+encodeURIComponent(x.dataset.chat));if(!c.error)draw(c);else toast(c.error,"bad")});
$("chPreviews").addEventListener("click",e=>{const b=e.target.closest("[data-rm]");if(!b)return;pending.splice(+b.dataset.rm,1);paint()});
const b=(id,fn)=>$(id).onclick=()=>busy($(id),fn);
b("chCreate",async()=>{const j=await api("/api/chats/setup",{passphrase:$("chP1").value,confirm:$("chP2").value});if(res(j,"Chat vault created")){$("chP1").value=$("chP2").value="";load()}});
b("chOpen",async()=>{const j=await api("/api/chats/unlock",{passphrase:$("chP").value});$("chP").value="";if(res(j,"Chats unlocked"))load()});
b("chLock",async()=>{res(await api("/api/chats/lock",{}));cur=null;pending=[];load()});
b("chNew",async()=>{const c=await api("/api/chats/new",{});if(res(c,"New chat")){draw(c);list()}});
b("chSend",async()=>{const m=$("chMsg").value;const images=pending.slice();const c=await api("/api/chats/send",{id:cur?cur.id:"",message:m,images});if(c.error){toast(c.error,"bad");if(/locked|vision/i.test(c.error))load();return}$("chMsg").value="";pending=[];paint();draw(c);list()});
b("chAttach",async()=>$("chFile").click());
$("chFile").onchange=()=>{for(const f of $("chFile").files)addFile(f);$("chFile").value=""};
$("chMsg").addEventListener("paste",e=>{const items=e.clipboardData&&e.clipboardData.items;if(!items)return;const files=[];for(const it of items){if(it.kind==="file"&&/^image\/(png|jpeg|webp|gif)$/.test(it.type))files.push(it.getAsFile())}if(!files.length)return;e.preventDefault();for(const f of files)addFile(f)});
b("chDel",async()=>{if(!cur)return;if(res(await api("/api/chats/delete",{id:cur.id}),"Chat deleted")){draw(null);list()}});
b("chSave",async()=>res(await api("/api/chats/settings",{settings:{system_prompt:$("chSys").value,temperature:+$("chTemp").value,max_tokens:+$("chMax").value,auto_lock_minutes:+$("chAuto").value}}),"Settings saved encrypted"));
async function exp(fmt){const j=await api("/api/chats/export?fmt="+fmt);if(j.error){toast(j.error,"bad");return}const a=document.createElement("a");a.href=URL.createObjectURL(new Blob([j.text],{type:"text/plain"}));a.download=j.filename;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),5000);toast(j.warning,"warn")}
b("chExpMd",()=>exp("md"));b("chExpJson",()=>exp("json"));
b("chClear",async()=>{const j=await api("/api/chats/clear",{confirm:$("chSure").checked,forget_vault:$("chForget").checked});if(res(j,`Deleted ${j.deleted_chats} chat(s)`)){$("chSure").checked=$("chForget").checked=false;cur=null;pending=[];draw(null);load()}});
victorExt.on("chats",load);})();
