/* CHQ-53 */
const DocFeatures={
 reviseBox(which,record,{off,draft}={}){
  const fit=record?.fit;
  const field={cv:'cv_markdown',letter:'cover_letter_markdown'};
  if((which!=='cv'&&which!=='letter')||!fit?.[field[which]])return '';
  const history=fit[which+'_revisions'];
  const count=history?.length||0;
  const latest=count?`<p class="mut">Revised ${count} ${count===1?'time':'times'} · last: "${esc(history[count-1].feedback)}"</p>`:'';
  return `<div class="doc-revise"><label class="f" for="rv-fix-${which}">What should change?</label>
   <textarea class="inp" id="rv-fix-${which}" rows="2" maxlength="1000" placeholder="e.g. Lead with the support work and keep the summary shorter">${draft?.startsWith('\n')?'\n':''}${esc(draft??'')}</textarea>
   <div class="acts"><button class="btn ghost" type="button" data-rv-revise="${which}"${off?' disabled':''}>Revise</button></div>
   <p class="mut">Changes wording, order and length only. Facts still come from your evidence, and the truth check runs again.</p>${latest}</div>`;
 },

 // CHQ-54
 storiesSection(record,{applied,off}={}){
  const stories=record?.fit?.stories||[];
  const canBuild=applied?.has(record?.jobId);
  if(!canBuild&&!stories.length)return '';
  const button=canBuild?`<button class="btn ghost" type="button" data-rv-stories${off?' disabled':''}>${stories.length?'Rebuild':'Build'} interview stories</button>`:'';
  const storyText=text=>esc(String(text??'').replace(/\bE-\d{3}\b/gi,'evidence'));
  const list=stories.map(story=>`<details class="story"><summary><b>${storyText(story.title)}</b> <small class="mut">${storyText(story.requirement)}</small></summary>
   <dl><dt>Situation</dt><dd>${storyText(story.situation)}</dd><dt>Task</dt><dd>${storyText(story.task)}</dd>
   <dt>Action</dt><dd>${storyText(story.action)}</dd><dt>Result</dt><dd>${storyText(story.result)}</dd></dl>
   <p class="mut">Evidence: ${storyText(evidenceNames(story.evidence))}</p></details>`).join('');
  return `<section class="sec" data-sec="stories"><div class="doc-h"><h3>Interview stories</h3>${button}</div>${list||'<p class="mut">Two to four STAR stories from your evidence, one per key requirement.</p>'}</section>`;
 },

 appliedIds(jobs,stages){
  return new Set(jobs.filter(job=>stages.includes(job['My status'])).map(job=>job._id));
 }
};

if(typeof renderResult==='function'){
 let DF_APPLIED=new Set();
 const DF_DRAFTS=new Map(),dfKey=(id,doc)=>id+'|'+doc;
 const baseDocBlock=docBlock;
 docBlock=function(title,which,text,extra='',record){
  const doc=which==='cl'?'letter':which,rec=record||CUR;
  const revise=DocFeatures.reviseBox(doc,rec,{off:!!OP,draft:DF_DRAFTS.get(dfKey(rec?._id,doc))});
  return baseDocBlock(title,which,text,extra+revise,record);
 };

 const baseRenderResult=renderResult;
 let renderedPostingId;
 renderResult=function(record){
  const active=document.activeElement;
  const typing=active&&/^rv-fix-/.test(active.id)?[renderedPostingId,active.id,active.selectionStart,active.selectionEnd]:null;
  baseRenderResult(record);
  renderedPostingId=record?._id;
  if(typing&&typing[0]===renderedPostingId){const box=document.getElementById(typing[1]);if(box){box.focus();box.setSelectionRange(typing[2],typing[3])}}
  const article=$('#result article.result');
  if(!article)return;
  const stories=DocFeatures.storiesSection(record,{applied:DF_APPLIED,off:!!OP});
  if(!stories)return;
  let insertBefore=null;
  for(let el=article.lastElementChild;el?.matches('p.mut');el=el.previousElementSibling)insertBefore=el;
  if(insertBefore)insertBefore.insertAdjacentHTML('beforebegin',stories);
  else article.insertAdjacentHTML('beforeend',stories);
 };

 const basePcState=pcState;
 pcState=async function(){
  const state=await basePcState();
  const wasApplied=DF_APPLIED.has(CUR?.jobId);
  DF_APPLIED=new Set(state.applied_jobs||[]);
  if(CUR&&wasApplied!==DF_APPLIED.has(CUR.jobId))renderResult(CUR);
  return state;
 };

 $('#result').addEventListener('input',event=>{
  const doc=/^rv-fix-(cv|letter)$/.exec(event.target.id||'')?.[1];
  if(doc&&CUR)DF_DRAFTS.set(dfKey(CUR._id,doc),event.target.value);
 });

 $('#result').addEventListener('click',async event=>{
  const button=event.target.closest('[data-rv-revise], [data-rv-stories]');
  if(!button||button.disabled||OP||!CUR)return;
  const doc=button.dataset.rvRevise;
  const payload={kind:doc?'revise':'stories',postingId:CUR._id};
  const key=doc?dfKey(payload.postingId,doc):null;
  let submittedDraft;
  if(doc){
   submittedDraft=$('#rv-fix-'+doc).value;
   const feedback=submittedDraft.trim();
   if(!feedback){toast('Write what should change first.',true);return}
   Object.assign(payload,{doc,feedback});
  }
  startOp(payload.kind,payload.postingId,null);
  try{await pcSubmit(payload);if(doc&&DF_DRAFTS.get(key)===submittedDraft)DF_DRAFTS.delete(key)}
  catch(error){toast(error.message,true)}
  finally{
   if(OP)endOp();
   if(CUR)renderResult(CUR);
  }
 });
}
