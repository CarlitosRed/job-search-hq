/* PC backend. Workbook remains the source of truth. */
let busy=false,READY=false,seenView=null;
const CAP={db:null,sample:null,downloads:null},NOTED=new Set(),TOOL_VIEWS=['search','review','to-review','fit-checks'];
const nowISO=()=>new Date().toISOString();
const use=()=>Promise.resolve(null);
function pcDate(value){const s=String(value||''),ns=/^\d{16,20}$/.test(s);if(!ns&&!/^\d{4}-\d{2}-\d{2}T/.test(s))return s;const d=new Date(ns?Number(s)/1e6:s);return Number.isNaN(d.getTime())?'Date unavailable':d.toLocaleDateString(undefined,{year:'numeric',month:'short',day:'numeric'})}
let PC_WAITING=false,PC_LAST_WRITE='';
async function pcHealth(){try{const h=await pcFetch('/api/health');let el=document.getElementById('pc-health');if(!el){el=document.createElement('small');el.id='pc-health';el.style.display='block';$('#sync').after(el)}el.textContent=h.scan?.message||'Scan status unavailable.'}catch{}}
// Save notices are UI state only.
let PC_SAVE_STAMP='',PC_SAVE_TIMER,PC_SAVE_FADE,PC_SAVE_ERROR=false,PC_SAVE_POINTER=false;
let PC_SAVE_SEEN=null;
// CHQ-43: this page's own saves are confirmed by their own message. Announcing them again in the bar above
// the views pushed the page down just as the next click was aimed, so their 'saved' stays quiet here.
const PC_QUIET=new Set();
function pcSaveHold(box){return PC_SAVE_POINTER||box.contains(document.activeElement)}
function pcSaveStop(box){clearTimeout(PC_SAVE_TIMER);clearTimeout(PC_SAVE_FADE);box.classList.remove('pc-save-fade')}
function pcSaveArm(box){
 pcSaveStop(box);if(PC_SAVE_ERROR||box.hidden||pcSaveHold(box))return;
 PC_SAVE_TIMER=setTimeout(()=>{
  if(pcSaveHold(box))return;
  if(matchMedia('(prefers-reduced-motion: reduce)').matches){box.hidden=true;return}
  box.classList.add('pc-save-fade');
  PC_SAVE_FADE=setTimeout(()=>{if(!pcSaveHold(box))box.hidden=true},180);
 },5000);
}
function pcSaveNotice(stamp,message,error=false,edit=null){
 let box=document.getElementById('pc-saves');
 if(!box){
  box=document.createElement('aside');box.id='pc-saves';box.hidden=true;
  box.addEventListener('pointerenter',()=>{PC_SAVE_POINTER=true;pcSaveStop(box)});
  box.addEventListener('pointerleave',()=>{PC_SAVE_POINTER=false;pcSaveArm(box)});
  box.addEventListener('focusin',()=>pcSaveStop(box));
  box.addEventListener('focusout',()=>setTimeout(()=>pcSaveArm(box),0));
  document.querySelector('.top').after(box);
 }
 // Identical five-second polls must neither restart the timer nor revive a dismissed notice.
 if(stamp===PC_SAVE_STAMP)return;
 PC_SAVE_STAMP=stamp;PC_SAVE_ERROR=error;pcSaveStop(box);
 box.className=error?'banner':'banner n';box.setAttribute('role',error?'alert':'status');
 box.setAttribute('aria-live',error?'assertive':'polite');box.setAttribute('aria-atomic','true');
 box.hidden=!message;if(!message){box.replaceChildren();return}
 const text=document.createElement('span');text.textContent=message;
 let button=box.querySelector('button');
 if(error||edit){
  if(!button){button=document.createElement('button');button.className='btn ghost';button.type='button'}
  button.textContent=edit?(edit.status==='waiting'?'Cancel waiting edit':'Dismiss after checking the spreadsheet'):'Dismiss';
  button.onclick=async()=>{
   if(!edit){pcSaveStop(box);box.hidden=true;return}
   button.disabled=true;
   try{await pcFetch('/api/writes/dismiss',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:edit.id})});await pcWrites();await reloadJobs(true)}
   catch{pcSaveNotice('unreachable','Server unreachable. Save status is unavailable. Check the spreadsheet before trying again.',true)}
   finally{button.disabled=false}
  };
  // Reuse the button so a polling update does not discard keyboard focus.
  for(const child of [...box.childNodes])if(child!==button)child.remove();
  box.prepend(text);if(!button.parentNode)box.append(button);
 }else box.replaceChildren(text);
 pcSaveArm(box);
}
async function pcWrites(){
 try{const data=await pcFetch('/api/writes'),items=data.writes||[];
 // Finished edits from before this page opened must never announce in this session.
 if(PC_SAVE_SEEN===null)PC_SAVE_SEEN=new Set(items.filter(w=>['saved','cancelled'].includes(w.status)).map(w=>w.id));
 const notices=items.filter(w=>!PC_SAVE_SEEN.has(w.id)&&!(w.status==='saved'&&PC_QUIET.has(w.id)));
 const pending=notices.filter(w=>['waiting','applying'].includes(w.status));
 const errors=notices.filter(w=>['conflict','needs_check','failed'].includes(w.status));
 // Preserve the queue's existing edit-blocking policy, including across connection loss.
 PC_WAITING=items.some(w=>['waiting','applying','conflict','needs_check'].includes(w.status));
 const w=errors[0]||pending[0]||notices[0];
 const relevant=errors.length||pending.length?[...errors,...pending]:w?[w]:[];
 const stamp=JSON.stringify(relevant.map(w=>[w.id,w.status,w.label,w.message]));
 const summary=[];
 if(errors.length>1)summary.push(`${errors.length} edits need attention.`);
 if(pending.length>1||errors.length&&pending.length)summary.push(`${pending.length} edit${pending.length===1?'':'s'} waiting or saving.`);
 const message=[...summary,...(w?[w.label+': '+w.message]:[])].join(' ');
 pcSaveNotice(stamp,message,!!errors.length,w&&['waiting','conflict','needs_check','failed'].includes(w.status)?w:null);
 const saved=items.filter(w=>w.status==='saved').map(w=>w.id).join(':');
 if(PC_LAST_WRITE&&PC_LAST_WRITE!==saved&&saved)await reloadJobs(true);
 PC_LAST_WRITE=saved||'none';
 }catch{pcSaveNotice('unreachable','Server unreachable. Save status is unavailable. Check the spreadsheet before trying again.',true)}
}
function checkText(j){return String(j._check||'')}
async function pcFetch(path,options={}){
 const r=await fetch(path,{cache:'no-store',...options});
 if(r.status===401){location.assign('/login');throw Error('Please sign in again.')}
 const d=await r.json();if(!r.ok)throw Error(d.error||'Could not complete this change.');return d;
}
// CHQ-43: a reload reply is older than the page when a newer reload was asked for, or a save was queued, sent
// or answered after it was asked for; drawing it would undo the save and roll back D.version.
// A newer reload draws instead (and is waited for); after a save moved on, ask again. Until a reply is drawn
// the reload stays owed, and the 5-second poll repays it even when the version looks current.
// Resolves true once a reply was drawn. The poll repays an owed reload only when none is in flight.
let PC_DATA_ASKED=0,PC_EDITS=0,PC_RELOAD=null,PC_RELOAD_OWED=false,PC_RELOADING=0;
function reloadJobs(silent=false){return PC_RELOAD=reloadOnce(silent)}
async function reloadOnce(silent){
 const asked=++PC_DATA_ASKED,edits=PC_EDITS;PC_RELOAD_OWED=true;PC_RELOADING++;
 try{const d=await pcFetch('/api/data');
 if(asked!==PC_DATA_ASKED){const drawn=await PC_RELOAD;if(drawn&&!silent)toast('Reloaded from your spreadsheet');return drawn}
 if(edits!==PC_EDITS)return await reloadOnce(silent);
 PC_RELOAD_OWED=false;Object.assign(D,d);
 D.jobs.forEach(j=>{enrich(j);if(NOTED.has(j._id))j._noteSaved=true});
 linkSiblings();READY=true;fillAdd();render();syncLabel();
 if(!silent)toast('Reloaded from your spreadsheet');
 return true;
 }catch(e){$('#sync').textContent='Connection lost. Your unsaved edits are still here.';if(!silent)toast(e.message,true);return false}
 finally{PC_RELOADING--}
}
function syncLabel(){ $('#sync').textContent=`${D.jobs.length} jobs · spreadsheet connected`; }
async function boot(){
 $('#requests').textContent='Search automation is awaiting setup. Your existing daily scan stays in place.';
 const b=document.createElement('button');b.className='btn ghost nav-link pc-signout';b.type='button';b.title='Sign out';
 b.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg><span class="l">Sign out</span>';
 b.onclick=async()=>{const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),3000);try{await pcFetch('/api/logout',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}',signal:controller.signal})}catch{}finally{clearTimeout(timer);location.assign('/login')}};
 const settings=document.createElement('button');
 settings.className='btn ghost nav-link pc-settings';settings.type='button';settings.title='Settings';
 settings.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg><span class="l">Settings</span><svg class="nav-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>';
 settings.onclick=()=>{if(typeof openPcSettings==='function')openPcSettings(settings);else location.assign('/settings')};
 $('#sync').parentNode.append(settings,b);
 // Finish adding and ordering sidebar buttons before the first job render.
 const reviewTab=pcReviewInit();
 fitChecksDraftInit();
 enhanceSidebarNav();
 applySidebarOrder();
 void pcReviewCheck(reviewTab);
 /* Load documents before jobs draw; older servers still provide the CV list. */
 try{pcDocs(await pcFetch('/api/docs').catch(()=>pcFetch('/api/cvs').then(d=>({cvs:d.files}))))}
 catch(e){toast(e.message,true)}
 await reloadJobs(true);
 await pcWrites();
 await pcHealth();
 try{await pcInit()}catch(e){toast('Could not initialize career tools. '+e.message,true)}
 setInterval(async()=>{if(busy||document.hidden)return;await pcWrites();await pcHealth();if(busy)return;try{if(PC_RELOAD_OWED){if(!PC_RELOADING)await reloadJobs(true);return}const d=await pcFetch('/api/version');if(!busy&&(d.version!==D.version||d.fitVersion!==D.fitVersion))await reloadJobs(true)}catch{}},5000);
}
async function waitForChoiceSave(id){
 for(;;){
  await new Promise(resolve=>setTimeout(resolve,5000));
  const {writes}=await pcFetch('/api/writes');
  const edit=writes.find(item=>item.id===id);
  if(edit?.status==='saved')return edit.result;
  if(!edit||!['waiting','applying'].includes(edit.status))throw Error(edit?.message||'Reload to check whether the change saved.');
 }
}
let PC_POST_QUEUE=Promise.resolve();
function post(url,p){
 PC_EDITS++;
 const run=()=>postNow(url,p);
 const next=PC_POST_QUEUE.then(run,run);
 PC_POST_QUEUE=next.catch(()=>{});
 return next;
}
async function postNow(url,p){
 PC_EDITS++;
 let payload=null;
 try{
 if(PC_WAITING){toast('An edit is waiting. Check the save message at the top first.',true);return null}
 const j=p.id?(p.sheet==='Contacts'?D.contacts:D.jobs).find(j=>j._id===p.id):null;
 payload={...p,version:D.version,requestId:crypto.randomUUID()};
 if(j){payload.row=j._row;payload.expect=p.sheet==='Contacts'?{Person:j.Person}:{Company:j.Company,Role:j.Role}}
 PC_QUIET.add(payload.requestId);  // quiet before sending: a poll may see it saved before this reply
 let d=await pcFetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
 if(d.queued){
  PC_QUIET.delete(payload.requestId);  // it waits: the bar reports the wait and, later, the save
  await pcWrites();
  const stageChange=url==='/api/update'&&p.sheet!=='Contacts'&&Object.hasOwn(p,'status');
  if(url!=='/api/star'&&!stageChange){toast('Your edit is waiting for Excel. It is not saved to the spreadsheet yet.',true);return null}
  d=await waitForChoiceSave(d.write.id);
 }
 PC_EDITS++;D.version=d.version;
 await pcWrites();
 if(url==='/api/add')await reloadJobs(true);
 return d;
 }catch(e){PC_QUIET.delete(payload?.requestId);await pcWrites();toast(e.message,true);return null}
}
function openSoon(id){if(byKey(id))openJob(id)}
