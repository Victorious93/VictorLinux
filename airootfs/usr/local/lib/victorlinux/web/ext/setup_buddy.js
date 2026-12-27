// Setup Buddy tab: toggleable offline partner setup guide + local small-model troubleshooter.
(()=>{
let S=null;
const PILL=st=>st==="PASS"?"ok":st==="WARNING"?"warn":st==="FAIL"?"bad":"mut";

function activeStep(){
 if(!S||!S.steps||!S.steps.length)return null;
 return S.steps.find(x=>x.id===S.current_step)||S.steps[0];
}

function render(){
 if(!S)return;
 const on=!!S.enabled;
 $("sbBadge").textContent=on?"● Setup Buddy on":"● Setup Buddy off";
 $("sbStatePill").textContent=on?"On":"Off";
 $("sbStatePill").className="pill "+(on?"ok":"mut");
 $("sbOn").disabled=on;
 $("sbOff").disabled=!on;
 $("sbOffNote").hidden=on;
 $("sbBody").hidden=!on;
 if(!on)return;

 const b=S.brain||{};
 $("sbBrainMeta").textContent=b.broker_note||"Local loopback model only (127.0.0.1).";
 $("sbBrainBanner").innerHTML=b.model_running
  ?'<div class="banner ok"><span><b>Local model running</b> ('+esc(b.mode)+') on 127.0.0.1. Interactive offline answers enabled.</span></div>'
  :'<div class="banner warn"><span><b>Local model not running.</b> '+esc(b.offline_notice||"Showing built-in deterministic offline guidance.")+'</span></div>';

 const statuses=S.step_statuses||{};
 $("sbSteps").innerHTML=(S.steps||[]).map(st=>{
  const cur=st.id===S.current_step;
  const cst=statuses[st.id]||"PENDING";
  const border=cur?"border-color:var(--cyan);background:#0d1a2b":"border-color:var(--bd);background:#0b0f1a";
  return '<button type="button" class="b s" data-sb-step="'+esc(st.id)+'" style="justify-content:space-between;width:100%;text-align:left;'+border+'">'+
   '<span><b>'+st.order+'.</b> '+esc(st.short_label||st.title)+'</span>'+
   '<span class="pill '+PILL(cst)+'">'+esc(cst)+'</span></button>';
 }).join("");

 const step=activeStep();
 if(step){
  $("sbStepTitle").innerHTML='<svg><use href="#i-play"/></svg>Step '+step.order+": "+esc(step.title);
  $("sbStepSummary").textContent=step.summary||"";
  $("sbPlainText").textContent=step.plain_english||"";
  $("sbExpect").textContent=step.what_you_should_see||"";
  $("sbCmd").textContent=step.command_preview||"";
  const needsConf=!!step.requires_confirmation;
  $("sbConfirmRow").hidden=!needsConf;
  $("sbConfirm").checked=false;
  $("sbAction").textContent=needsConf?"Confirm step command":"Run checks for this step";
  const idx=S.steps.findIndex(x=>x.id===step.id);
  $("sbPrev").disabled=idx<=0;
  $("sbNext").disabled=idx<0||idx>=S.steps.length-1;
 }
 renderChecks();
}

function renderChecks(){
 const rep=S&&S.checks;
 if(!rep||!rep.checks||!rep.checks.length){
  $("sbOverallPill").textContent="Not run yet";
  $("sbOverallPill").className="pill mut";
  $("sbSummaryCounts").textContent="Run checks to see PASS, WARNING, and FAIL details.";
  $("sbRocmBanner").innerHTML="";
  $("sbChecksTable").innerHTML='<tr><td class="mut">No checks run yet. Click "Run PC &amp; stack checks" above.</td></tr>';
  return;
 }
 const sum=rep.summary||{};
 $("sbOverallPill").textContent="Overall: "+(sum.overall||"—");
 $("sbOverallPill").className="pill "+(sum.overall==="PASS"?"ok":"bad");
 $("sbSummaryCounts").textContent="Passed: "+(sum.passed||0)+" · Warnings: "+(sum.warnings||0)+" · Failed: "+(sum.failed||0)+(S.last_checked_at?" · "+S.last_checked_at:"");
 $("sbRocmBanner").innerHTML=sum.rocm_warning_applied
  ?'<div class="banner warn"><span><b>ROCm WARNING rule active:</b> Vulkan passed and the local model answered, so the ROCm/gfx1030 check is a WARNING rather than a FAIL.</span></div>'
  :"";
 $("sbChecksTable").innerHTML="<tr><th>Status</th><th>Check</th><th>Result</th></tr>"+rep.checks.map(c=>
  '<tr data-sb-check="'+esc(c.id)+'"><td><span class="pill '+PILL(c.status)+'">'+esc(c.status)+'</span></td><td><code>'+esc(c.id)+'</code></td><td>'+esc(c.message)+'</td></tr>'
 ).join("");
}

async function load(){
 const j=await api("/api/setup-buddy/state");
 if(j.error&&j.enabled===undefined){toast(j.error,"bad");return}
 S=j;
 render();
}

async function setEnabled(on){
 const j=await api("/api/setup-buddy/toggle",{enabled:on});
 if(res(j)){$("sbActionOut").textContent="";await load();}
}

async function pickStep(id){
 const j=await api("/api/setup-buddy/step",{step_id:id});
 if(j.error){toast(j.error,"bad");return}
 if(S)S.current_step=j.current_step;
 $("sbActionOut").textContent="";
 render();
}

async function runChecks(){
 const j=await api("/api/setup-buddy/check",{});
 if(j.error){toast(j.error,"bad");return}
 if(S){S.checks=j.checks;S.last_checked_at=j.last_checked_at;S.step_statuses=j.step_statuses;}
 render();
 toast("Setup Buddy checks finished ("+(j.checks.summary.overall||"done")+").",j.checks.summary.overall==="PASS"?"ok":"warn");
}

async function runAction(){
 const step=activeStep();if(!step)return;
 const j=await api("/api/setup-buddy/action",{step_id:step.id,confirm:!!$("sbConfirm").checked});
 if(j.error){
  $("sbActionOut").innerHTML='<div class="banner bad"><span>'+esc(j.error)+'</span></div>';
  toast(j.error,"bad");
  return;
 }
 if(j.checks){
  if(S){S.checks=j.checks;S.last_checked_at=j.last_checked_at;S.step_statuses=j.step_statuses;}
  render();
  $("sbActionOut").innerHTML='<div class="banner ok"><span>Checks updated.</span></div>';
  return;
 }
 $("sbActionOut").innerHTML='<div class="banner ok"><span>'+esc(j.message||"Confirmed.")+'</span></div>';
 toast("Step command confirmed.","ok");
}

async function askQuestion(override){
 const q=(override!==undefined?override:$("sbQuestion").value).trim();
 if(!q){toast("Type a question first.","warn");return}
 $("sbQuestion").value=q;
 const step=activeStep();
 const j=await api("/api/setup-buddy/ask",{question:q,step_id:step?step.id:undefined});
 if(j.error){toast(j.error,"bad");return}
 $("sbAnswerNotice").innerHTML=j.model_running
  ?'<div class="banner ok"><span>Answered by local model ('+esc(j.source)+') on 127.0.0.1.</span></div>'
  :'<div class="banner warn"><span>'+esc(j.notice||"Local model is not running — showing built-in offline guidance.")+'</span></div>';
 $("sbAnswer").textContent=j.answer||"";
 $("sbAnswer").hidden=false;
}

$("sbOn").onclick=()=>setEnabled(true);
$("sbOff").onclick=()=>setEnabled(false);
$("sbRunChecks").onclick=()=>runChecks();
$("sbAction").onclick=()=>runAction();
$("sbAsk").onclick=()=>askQuestion();
$("sbQuestion").onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();askQuestion();}};
$("sbSteps").onclick=e=>{const b=e.target.closest("[data-sb-step]");if(b)pickStep(b.dataset.sbStep);};
$("sbPrev").onclick=()=>{const st=activeStep();if(!st||!S)return;const i=S.steps.findIndex(x=>x.id===st.id);if(i>0)pickStep(S.steps[i-1].id);};
$("sbNext").onclick=()=>{const st=activeStep();if(!st||!S)return;const i=S.steps.findIndex(x=>x.id===st.id);if(i>=0&&i<S.steps.length-1)pickStep(S.steps[i+1].id);};
document.querySelectorAll("[data-sb-q]").forEach(btn=>{btn.onclick=()=>askQuestion(btn.dataset.sbQ);});
victorExt.on("setup_buddy",load);
})();
