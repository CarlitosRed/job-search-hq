/* PC career tasks. Server owns prompts and records. */
let PC_LETTER='',CLS=[],REPORTS=[],PC_DOC_STAMP='';
async function pcState(){
 const data=await pcFetch('/api/ai/state');
 // Refuse a stale server/page pair.
 if(data.rubric_version!==RUBRIC_VERSION)throw Error('Rubric version mismatch: restart HQ with the matching page and worker.');
 EVIDENCE_TITLES=data.evidence_titles||{};
 gotPostings(data.postings||[]);
 if(CUR){const fresh=POSTINGS.find(p=>p._id===CUR._id);if(fresh){CUR=fresh;renderResult(CUR)}}return data;
}
async function pcInit(){
 CAP.sample={};CAP.downloads={};
 CAP.db={doc:path=>({update:async patch=>{
  if(!path.startsWith('postings/')||Object.keys(patch).some(k=>k!=='jobId'))throw Error('This change requires a separate reviewer.');
  return pcFetch('/api/ai/link',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:path.slice(9),jobId:patch.jobId})});
 }})};
 PH={maxCount:5,maxInputBytes:8*1024*1024,mediaTypes:['image/jpeg','image/png']};
 $('#r-file').accept=PH.mediaTypes.join(',');$('#r-photos').hidden=false;renderThumbs();
 $('#r-go').disabled=false;$('#s-go').disabled=false;
 const state=await pcState();
 await pcSearchState();
 setInterval(()=>{if(!document.hidden&&(S.view==='search'||PC_SEARCHES.some(s=>['queued','running'].includes(s.status))))pcSearchState()},2500);
 const active=state.tasks.find(t=>['queued','running'].includes(t.status));
 if(active)pcResume(active.id,active.kind).catch(e=>toast(e.message,true));
}
function pcPause(ms){return new Promise(resolve=>setTimeout(resolve,ms))}
async function pcResume(id,kind){
 if(!OP)startOp(kind,CUR?CUR._id:'',null);
 try{for(;;){const state=await pcState(),task=state.tasks.find(t=>t.id===id);
  if(!task)throw Error('This task is no longer listed. Reload the page.');
  if(task.status==='done'){const r=POSTINGS.find(r=>r._id===task.result);if(r){CUR=r;renderResult(r)}return r}
  if(['failed','interrupted'].includes(task.status))throw Error(task.message);
  setOp(task.message+' You can close the page and return later.',true);await pcPause(1500);
 }}catch(e){$('#r-err').textContent=e.message;$('#r-err').hidden=false;throw e}finally{endOp()}
}
async function pcSubmit(payload){
 const data=await pcFetch('/api/ai/submit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...payload,requestId:crypto.randomUUID()})});
 return pcResume(data.id,payload.kind);
}
analyze=async function(){
 if(OP)return;await IMGQ;$('#r-err').hidden=true;
 /* The sentiment step opens after this analysis only when "Write a cover letter" started it for this job. */
 if(PC_LETTER&&PC_LETTER!==REVIEW_JOB)PC_LETTER='';
 const posting={company:$('#r-company').value.trim(),role:$('#r-role').value.trim(),link:$('#r-link').value.trim(),text:$('#r-text').value.trim(),jobId:REVIEW_JOB||''};
 startOp('analyze','',null);
 try{const images=[];for(const image of await prepImages()){images.push(await new Promise((resolve,reject)=>{const r=new FileReader;r.onload=()=>resolve(String(r.result).split(',')[1]);r.onerror=reject;r.readAsDataURL(image)}))}
 const result=await pcSubmit({kind:'analyze',posting,images});if(result){$('#f-review').reset();clearImages();REVIEW_JOB='';store.set('rdraft',null);$('#r-msg').textContent='Analysis saved. Choose a document below if you want one.';$('#result').scrollIntoView({block:'start'});
  /* "Write a cover letter" from a job: the sentiment step opens next. Nothing is written until he answers it. */
  if(PC_LETTER){PC_LETTER='';CUR=result;openSent()}}
 else PC_LETTER='';
 }catch(e){PC_LETTER='';$('#r-err').textContent=e.message;$('#r-err').hidden=false}finally{if(OP)endOp()}
};
makeDoc=async function(kind,sentiment=''){
 if(OP||!CUR)return;startOp(kind,CUR._id,null);
 try{await pcSubmit({kind,postingId:CUR._id,sentiment,withoutSentiment:kind==='letter'&&!sentiment.trim()});if(kind==='letter')SENT.id='';renderResult(CUR)}
 catch(e){toast(e.message,true)}finally{if(OP)endOp()}
};
submitApplyDraft=async function(kind,type){
 if(OP||!CUR)return;
 const payload={kind,postingId:CUR._id,...(kind==='answers'?{questions:$('#r-questions').value.trim()}:{type})};
 $('#r-err').hidden=true;
 startOp(kind,CUR._id,null);
 try{await pcSubmit(payload)}
 catch(e){toast(e.message,true)}
 finally{if(OP)endOp()}
};
/* Downloads stay on the page: fetch, then save the blob. A failure shows a message; the page never navigates away. */
const PCDL=new Set();
async function pcDownload(url,fallback,button){if(PCDL.has(url))return;PCDL.add(url);if(button)button.disabled=true;
 try{const r=await fetch(url,{cache:'no-store'});if(r.status===401){location.assign('/login');return}
  if(!r.ok)throw Error(r.status===404?'That file is not available. Reload the page; if it persists, HQ on the PC may need a restart.':'Could not download this file. Try again.');
  const blob=await r.blob(),href=URL.createObjectURL(blob),a=document.createElement('a');a.href=href;a.download=(/filename="([^"]+)"/.exec(r.headers.get('Content-Disposition')||'')||[])[1]||fallback;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(href),30000)}
 catch(x){toast(x.message||'Could not download this file.',true)}finally{PCDL.delete(url);if(button)button.disabled=false}}
downloadCv=async function(id){return pcDownload('/api/cvs/'+encodeURIComponent(id),'CV.docx',null)};
/* "Check fit and create CV" never inherits a pending "Write a cover letter". */
let PC_FIT_DRAFT_FROM_LETTER=false;
const pcReviewFromJob=reviewFromJob;reviewFromJob=function(j){PC_LETTER='';if(!PC_FIT_DRAFT_FROM_LETTER&&j&&j._id&&typeof fitChecksDraftRecordClick==='function')fitChecksDraftRecordClick(j);return pcReviewFromJob(j)};
let PC_TRIM=null;
function pcTrimCard(record){
 const fit=record?.fit,warning=fit?.cv_page_warning;
 if(!warning)return '';
 const state=PC_TRIM?.id===record._id&&PC_TRIM?.content===fit.cv_markdown?PC_TRIM:null;
 const preview=state?.preview,off=OP||state?.busy?' disabled':'';
 return `<div data-cv-trim><div class="acts"><p>${esc(warning)}</p>
  ${preview?'':`<button class="btn ghost" type="button" data-pc-trim="preview"${off}>Trim to one page</button>`}</div>
  ${preview?`<p>About ${preview.pages.toFixed(1)} pages after trimming.</p>
   ${preview.removed.length?`<ul class="plain">${preview.removed.map(line=>`<li>${esc(line)}</li>`).join('')}</ul>`:'<p>There are no lines to remove.</p>'}
   <div class="acts">
   ${preview.removed.length?`<button class="btn" type="button" data-pc-trim="apply"${off}>Remove these lines</button>`:''}
   <button class="btn ghost" type="button" data-pc-trim="keep"${off}>Keep all</button></div>`:''}
  ${state?.message?`<p role="status">${esc(state.message)}</p>`:''}</div>`;
}
docBlock=function(title,which,text,extra='',record){return `<section class="sec" data-sec="${which}"><div class="doc-h"><h3>${title}</h3><button class="btn ghost" type="button" data-doc="${which}" data-do="copy">Copy</button><button class="btn ghost" type="button" data-pc-doc="${which}">Download draft .docx</button></div><pre class="doc">${esc(text)}</pre>${which==='cv'?pcTrimCard(record):''}${extra}</section>`};
$('#result').addEventListener('click',async e=>{
 const button=e.target.closest('[data-pc-trim]');
 if(!button||!CUR?.fit?.cv_page_warning||OP||PC_TRIM?.busy)return;
 const action=button.dataset.pcTrim,id=CUR._id,content=CUR.fit.cv_markdown;
 if(action==='keep'){PC_TRIM=null;renderResult(CUR);return}
 const preview=PC_TRIM?.id===id&&PC_TRIM?.content===content?PC_TRIM.preview:null;
 if(action==='apply'&&!preview)return;
 const state=PC_TRIM={id,content,preview,busy:true};
 renderResult(CUR);
 try{
  const request=action==='apply'?{id,draftHash:preview.draftHash,previewHash:preview.previewHash}:
   {id,draftHash:CUR.fit.cv_draft_hash};
  const result=await pcFetch('/api/ai/cv-trim/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(request)});
  if(action==='preview')state.preview=result;
  else{PC_TRIM=null;gotPostings(POSTINGS.map(p=>p._id===id?result.posting:p));toast('Trimmed CV saved as a draft.')}
 }catch(x){state.message=x.message}
 finally{state.busy=false;if(CUR?._id===id)renderResult(CUR)}
});
document.addEventListener('click',async e=>{const b=e.target.closest('[data-pc-doc]');if(!b||!CUR)return;e.stopImmediatePropagation();b.disabled=true;
 try{const r=await fetch('/api/ai/export',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:CUR._id,kind:b.dataset.pcDoc==='cv'?'cv':'letter'})});
 if(!r.ok){const error=await r.json().catch(()=>({}));throw Error(error.error||'Could not export this draft. Sign in again if your session ended.')}
 const blob=await r.blob(),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=(/filename="([^"]+)"/.exec(r.headers.get('Content-Disposition')||'')||[])[1]||'HQ_DRAFT.docx';a.click();setTimeout(()=>URL.revokeObjectURL(url),30000);
 pcDocs(await pcFetch('/api/docs'));
 }catch(x){toast(x.message,true)}finally{b.disabled=false}},true);
/* ---------- Documents tab: CVs, cover letters, reports. Claude · HQ Builder (Opus), 2026-11-05. ----------
   Lists come from /api/docs (allowlisted files in work/). Downloads are fetched and saved as blobs; a report is
   read as data blocks and built here with textContent only, never innerHTML of file content. */
const pcPairs=()=>new Set([...CVS,...CLS].map(d=>d.kind+':'+d.pair));
function pcDocRow(d,other){const has=pcPairs().has(other+':'+d.pair);
 return `<li>${av(d.company,'sm')}<span class="t"><b>${esc(d.title)}</b><small>${esc(pcDate(d.created||d.updated))} · <span class="chip">${d.made_by==='site'?'Made by the site':'Made outside the site'}</span>${has?` · <span class="chip g">${other==='cl'?'Has a cover letter':'Has a CV'}</span>`:''}${d.clean===false?` · <span class="chip a" title="A line such as Sentiment:, Signed : or [DRAFT] is in this file. Check it before sending.">Has notes</span>`:''}</small></span><button class="btn pc-dl" type="button" data-pc-file="${esc(d.id)}" data-kind="${esc(d.kind)}" aria-label="Download ${esc(d.title)} ${d.kind==='cl'?'cover letter':'CV'}">${IC.dl}<span>Download</span></button></li>`}
function pcDocs(data){
 CVS=(Array.isArray(data.cvs)?data.cvs:[]).slice().sort((a,b)=>String(b.updated).localeCompare(String(a.updated))||String(a.title).localeCompare(String(b.title)));
 CLS=(Array.isArray(data.letters)?data.letters:[]).slice().sort((a,b)=>String(b.updated).localeCompare(String(a.updated))||String(a.title).localeCompare(String(b.title)));
 REPORTS=Array.isArray(data.reports)?data.reports:[];
 const notes=Array.isArray(data.evidence_notes)?data.evidence_notes:[],box=$('#evidence-notes');
 const stamp=JSON.stringify([CVS,CLS,REPORTS,notes]);if(stamp===PC_DOC_STAMP)return;PC_DOC_STAMP=stamp;
 box.replaceChildren();box.hidden=!notes.length;
 if(notes.length){const h=document.createElement('b');h.textContent='Evidence that needs fixing';box.append(h);const list=document.createElement('ul');for(const note of notes){const li=document.createElement('li');li.textContent=String(note.title||'Evidence entry')+': '+evidenceText(note.note);list.append(li)}box.append(list)}
 $('#cvs').innerHTML=CVS.length?`<ul class="cvl">${CVS.map(d=>{const rationale=REPORTS.find(r=>r.cv_id===d.id);const row=pcDocRow(d,'cl');return rationale?row.replace('</li>',`<button class="btn ghost pc-dl" type="button" data-pc-report="${esc(rationale.id)}" data-fmt="md" aria-label="Download rationale notes for ${esc(d.title)}">${IC.dl}<span>Notes .md</span></button></li>`):row}).join('')}</ul>`:'<p class="mut">No CV files yet.</p>';
 $('#cls').innerHTML=CLS.length?`<ul class="cvl">${CLS.map(d=>pcDocRow(d,'cv')).join('')}</ul>`:'<p class="mut">No cover letter files yet.</p>';
 $('#reports').innerHTML=REPORTS.length?`<ul class="cvl">${REPORTS.map(r=>`<li><span class="t"><b>${esc(r.title)}</b><small>${esc(pcDate(r.updated))}</small></span><span class="pc-acts"><button class="btn" type="button" data-pc-read="${esc(r.id)}">Read</button><button class="btn ghost pc-dl" type="button" data-pc-report="${esc(r.id)}" data-fmt="md">${IC.dl}<span>.md</span></button><button class="btn ghost pc-dl" type="button" data-pc-report="${esc(r.id)}" data-fmt="docx">${IC.dl}<span>.docx</span></button></span></li>`).join('')}</ul>`:'<p class="mut">No reports yet.</p>';
 if(READY&&($('#drawer').classList.contains('on')||S.view==='list'))render();
 if(READY&&S.view==='fit-checks'&&typeof renderFitChecksDraftView==='function')renderFitChecksDraftView()}
gotCvs=function(files){pcDocs({cvs:files,letters:CLS,reports:REPORTS})};
function pcJobSiteDocs(j){const docs=[...CVS,...CLS],newest=(a,b)=>String(b.created||b.updated).localeCompare(String(a.created||a.updated));
 return docs.filter(d=>d.made_by==='site'&&d.job_id===j._id).sort(newest)}
function pcJobDocFacts(j){const site=pcJobSiteDocs(j);
 return site.map(d=>`<dt>${d.kind==='cl'?'Cover letter':'CV'}</dt><dd>${d.kind==='cl'?'Cover letter':'CV'} for this role, made by the site on ${esc(pcDate(d.created))}</dd>`).join('')}
function pcJobDocs(j){const docs=[...CVS,...CLS],newest=(a,b)=>String(b.created||b.updated).localeCompare(String(a.created||a.updated));
 const site=pcJobSiteDocs(j);
 const outside=docs.filter(d=>d.made_by!=='site'&&alnum(d.company)&&alnum(j.Company).startsWith(alnum(d.company))).sort(newest);
 const button=(d,label,aria=label)=>`<button class="btn ghost" type="button" data-pc-file="${esc(d.id)}" data-kind="${esc(d.kind)}" aria-label="${esc(aria)}">${IC.dl}${esc(label)}</button>`;
 const files=(site.length||outside.length)?`<div class="pc-job-docs">${site.length?`<div class="pc-job-site-btns">${site.map(d=>button(d,d.kind==='cl'?'Download cover letter (.docx)':'Download CV (.docx)')).join('')}</div>`:''}${outside.length?`<section class="pc-older"><p>Older files for ${esc(j.Company)} (made outside the site)</p>${outside.map(d=>`<div class="pc-job-file"><span>${esc(d.title)} · ${esc(pcDate(d.created||d.updated))}</span>${button(d,'Download '+(d.kind==='cl'?'cover letter':'CV'),'Download '+d.title+' '+(d.kind==='cl'?'cover letter':'CV')+' (made outside the site)')}</div>`).join('')}</section>`:''}</div>`:'';
 return `${files}<button class="btn ghost" type="button" data-pc-letter="${esc(j._id)}">Write a cover letter</button>`}
function pcWriteLetter(j){
 const done=POSTINGS.filter(p=>p.jobId===j._id).sort((a,b)=>String(b.createdAt||'').localeCompare(String(a.createdAt||'')))[0];
 if(done){if($('#drawer').classList.contains('on')&&closeDrawers()===false)return;S.view='review';render();CUR=done;openSent();return}
 PC_FIT_DRAFT_FROM_LETTER=true;try{reviewFromJob(j)}finally{PC_FIT_DRAFT_FROM_LETTER=false}
 if(S.view!=='review')return;PC_LETTER=j._id;
 const h=$('#r-hint');h.textContent='Writing a cover letter for '+(j.Company||'this job')+'. Paste the posting text or add a photo, then tap Analyze. Next you choose what the letter should transmit; nothing is written before that.';h.hidden=false}
function pcRuns(el,runs){for(const r of Array.isArray(runs)?runs:[]){const t=String(r[0]??'');if(r[1]){const b=document.createElement('b');b.textContent=t;el.append(b)}else el.append(document.createTextNode(t))}}
function pcReport(view){const box=$('#report-view');box.replaceChildren();
 const head=document.createElement('div');head.className='doc-h';const h=document.createElement('h3');h.textContent=view.title||view.name;head.append(h);
 const mk=(label,attrs)=>{const b=document.createElement('button');b.type='button';b.className='btn ghost';b.textContent=label;for(const[k,v]of Object.entries(attrs))b.setAttribute(k,v);head.append(b)};
 mk('Download .md',{'data-pc-report':view.id,'data-fmt':'md'});mk('Download .docx',{'data-pc-report':view.id,'data-fmt':'docx'});mk('Close',{'data-pc-close':'1'});
 const body=document.createElement('div');body.className='rep-body';
 for(const b of Array.isArray(view.blocks)?view.blocks:[]){let n;
  if(b.type==='h'){n=document.createElement('h'+(Math.min(3,Math.max(1,+b.level||1))+2));pcRuns(n,b.runs)}
  else if(b.type==='p'){n=document.createElement('p');pcRuns(n,b.runs)}
  else if(b.type==='ul'){n=document.createElement('ul');for(const it of b.items||[]){const li=document.createElement('li');pcRuns(li,it);n.append(li)}}
  else if(b.type==='table'){n=document.createElement('ul');n.className='rep-rows';for(const row of b.rows||[]){const li=document.createElement('li');
   for(const c of row){const line=document.createElement('div');if(c.label){const l=document.createElement('b');l.textContent=c.label+': ';line.append(l)}pcRuns(line,c.runs);li.append(line)}n.append(li)}}
  if(n)body.append(n)}
 box.append(head,body);box.hidden=false;box.scrollIntoView({block:'start'})}
document.addEventListener('click',async e=>{const t=e.target.closest('[data-pc-file],[data-pc-report],[data-pc-read],[data-pc-close],[data-pc-letter]');if(!t)return;e.stopImmediatePropagation();e.preventDefault();
 /* A CV goes through /api/cvs, which every HQ version serves; letters and reports need the Documents routes. */
 if(t.dataset.pcFile)return pcDownload((t.dataset.kind==='cl'?'/api/docs/':'/api/cvs/')+encodeURIComponent(t.dataset.pcFile),t.dataset.kind==='cl'?'Cover_letter.docx':'CV.docx',t);
 if(t.dataset.pcReport){const f=t.dataset.fmt==='docx'?'docx':'md';return pcDownload('/api/reports/'+encodeURIComponent(t.dataset.pcReport)+'/'+f,'report.'+f,t)}
 if(t.dataset.pcClose){$('#report-view').hidden=true;return}
 if(t.dataset.pcLetter){const j=byKey(t.dataset.pcLetter);if(j)pcWriteLetter(j);return}
 t.disabled=true;try{pcReport(await pcFetch('/api/reports/'+encodeURIComponent(t.dataset.pcRead)))}catch(x){toast(x.message,true)}finally{t.disabled=false}},true);
/* On-demand discovery is separate from document tasks. Results never enter the workbook until the owner saves a lead. */
let PC_SEARCHES=[],PC_SEARCH_BUSY=false,PC_SEARCH_FETCH=false,PC_SEARCH_STAMP='';
function pcSearchLink(value){try{const u=new URL(String(value||''));return u.protocol==='https:'&&!u.username&&!u.password?u.href:''}catch{return ''}}
function pcExactLink(value){return pcSearchLink(value)?String(value):''}
function pcSearchKey(value){const u=pcSearchLink(value);return u?u.replace(/#.*$/,'').replace(/\/$/,''):''}
function pcSearchJob(result){const link=pcSearchKey(result.link);return link?D.jobs.find(j=>pcSearchKey(j.Link)===link):null}
function pcSearchError(message){const el=$('#s-err');el.textContent=message;el.hidden=false}
function pcRenderSearch(data){
 PC_SEARCHES=Array.isArray(data.searches)?data.searches:[];
 const sources=Array.isArray(data.sources)?data.sources:[],scope=$('#s-sources');
 if(scope)scope.textContent=sources.length?'Searches these company boards: '+sources.map(s=>s.label).join(', ')+'. Other employers are not included.':'Searches the configured company boards. Other employers are not included.';
 const stamp=JSON.stringify([PC_SEARCHES,D.jobs.map(j=>[j._id,j.Link])]);if(stamp===PC_SEARCH_STAMP)return;PC_SEARCH_STAMP=stamp;
 const active=PC_SEARCHES.some(s=>['queued','running'].includes(s.status));$('#s-go').disabled=PC_SEARCH_BUSY||active;
 $('#s-go').textContent=active?'Search running…':'Search now';
 const labels={queued:['Queued','a'],running:['Searching','b'],completed:['Finished','g'],failed:['Failed','r'],interrupted:['Interrupted','a']};
 $('#requests').innerHTML=PC_SEARCHES.length?PC_SEARCHES.map(s=>{const label=labels[s.status]||['Status unavailable','a'],results=Array.isArray(s.results)?s.results:[],errors=Array.isArray(s.sourceErrors)?s.sourceErrors:[];
  return `<article class="rq pc-search"><div class="rq-h"><h3>${esc(s.query||'Job search')}</h3><span class="chip ${label[1]}"><i class="dot"></i>${label[0]}</span></div>
   <p class="d-meta">${[s.location,s.remote?'Remote only':'',pcDate(s.created)].filter(Boolean).map(x=>`<span>${esc(x)}</span>`).join('')}</p>
   <p class="pc-search-message" role="status">${esc(s.message||'Waiting for an update.')}</p>
   ${Number.isInteger(s.sourcesChecked)&&Number.isInteger(s.sourcesTotal)?`<p class="mut">Company boards checked: ${s.sourcesChecked} of ${s.sourcesTotal}.</p>`:''}
   ${errors.length?'<p class="banner a">Some company boards could not be checked. These results cover only the boards that responded; try again later.</p>':''}
   ${s.truncated?'<p class="banner a">Only the first matching jobs are shown. Add a more specific role keyword or location to narrow your search.</p>':''}
   ${results.length?`<p class="mut">${results.length} result${results.length===1?'':'s'} · Check each posting for eligible countries and requirements.</p><ul class="pc-results">${results.map(r=>{const job=pcSearchJob(r),link=pcSearchLink(r.link);return `<li><div class="pc-result-head"><div class="t"><h4>${esc(r.role||'Role not listed')}</h4><p><b>${esc(r.company||'Company not listed')}</b>${r.location?' · '+esc(r.location):''}</p></div>${job?'<span class="chip g">In your tracker</span>':''}</div>
    ${r.summary?`<p class="pc-result-summary">${esc(r.summary)}</p>`:''}<p class="mut pc-result-source">Source: ${esc(r.source||'Company job board')}${r.checkedAt?' · Checked '+esc(pcDate(r.checkedAt)):''}</p>
    <div class="pc-result-actions">${link?`<a class="btn ghost" href="${esc(link)}" target="_blank" rel="noopener noreferrer">Open posting<span class="sr"> (opens a new tab)</span></a>`:'<span class="mut">Posting link unavailable</span>'}<button class="btn" type="button" data-pc-search="${esc(s.id)}" data-pc-result="${esc(r.id)}"${!link?' disabled':''}>${job?'View in tracker':'Add to tracker'}</button></div></li>`}).join('')}</ul>`:s.status==='completed'?'<p class="mut">No matching jobs on these boards. Try fewer role keywords, clear the location, or turn off Remote only.</p>':''}
   ${['failed','interrupted'].includes(s.status)?`<button class="btn ghost" type="button" data-pc-retry="${esc(s.id)}">Use this search again</button>`:''}</article>`}).join(''):'<p class="mut">No searches yet. Search now to check the listed company boards; results stay here until you choose to add a lead.</p>';
}
async function pcSearchState(){if(PC_SEARCH_FETCH)return;PC_SEARCH_FETCH=true;
 try{const data=await pcFetch('/api/search/state');pcRenderSearch(data);if($('#s-err').dataset.connection==='1'){$('#s-err').hidden=true;delete $('#s-err').dataset.connection}return data}
 catch(e){$('#s-err').dataset.connection='1';pcSearchError(e.message+' Your previous results are kept. Reload or try again when the server is available.');if(!PC_SEARCH_STAMP)$('#requests').textContent='Search results could not be loaded.'}
 finally{PC_SEARCH_FETCH=false}}
async function pcSubmitSearch(){if(PC_SEARCH_BUSY)return;const query=$('#s-what').value.trim(),location=$('#s-where').value.trim();$('#s-err').hidden=true;
 if(query.length<2){pcSearchError('Add a role keyword, such as analyst or automation.');$('#s-what').focus();return}
 PC_SEARCH_BUSY=true;$('#s-go').disabled=true;$('#s-msg').textContent='Starting your search…';
 try{await pcFetch('/api/search/submit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({query,location,remote:$('#s-remote').checked,requestId:crypto.randomUUID()})});
  $('#s-msg').textContent='Search started. You can close the page and return later. Nothing is added to the tracker yet.';await pcSearchState()}
 catch(e){pcSearchError(e.message);$('#s-msg').textContent='Search was not confirmed. Check Your searches below before trying again.'}
 finally{PC_SEARCH_BUSY=false;$('#s-go').disabled=PC_SEARCHES.some(s=>['queued','running'].includes(s.status));$('#s-go').textContent=$('#s-go').disabled?'Search running…':'Search now'}
}
$('#f-search').addEventListener('submit',e=>{e.preventDefault();e.stopImmediatePropagation();pcSubmitSearch()},true);
$('#requests').setAttribute('aria-live','polite');
$('#requests').addEventListener('click',e=>{const retry=e.target.closest('[data-pc-retry]');if(retry){const s=PC_SEARCHES.find(x=>x.id===retry.dataset.pcRetry);if(s){$('#s-what').value=s.query||'';$('#s-where').value=s.location||'';$('#s-remote').checked=!!s.remote;$('#s-msg').textContent='Search loaded. Tap Search now to run it again.';$('#f-search').scrollIntoView({block:'start'})}return}
 const b=e.target.closest('[data-pc-result]');if(!b)return;const s=PC_SEARCHES.find(x=>x.id===b.dataset.pcSearch),r=s?.results?.find(x=>x.id===b.dataset.pcResult);if(!r)return;
 const job=pcSearchJob(r);if(job){openJob(job._id);return}
 if(!READY||!D.sheets.length){toast('Your job lists are not available yet. Reload the spreadsheet first.',true);return}
 if(PC_WAITING){toast('An edit is waiting. Check the save message at the top before adding another lead.',true);return}
 openAdd();if(!$('#addDlg').open)return;const f=$('#addForm'),put=(name,value)=>{const el=f.elements.namedItem(name);if(el)el.value=String(value||'')};
 put('Company',r.company);put('Role',r.role);put('Where',r.location);put('Link',pcSearchLink(r.link));put('Source',r.source||'Company job board');
 put('My status',STAGE_DATA.new_row);
 put('Notes','Source: '+(r.source||'Company job board')+'\nChecked: '+pcDate(r.checkedAt)+'\nNext step: Read the posting and check the eligible countries before applying.');
 $('#addErr').textContent='Check the list and details, then tap Add lead to save this job.';$('#addErr').hidden=false;
});
$('.seg').addEventListener('click',e=>{if(e.target.closest('[data-v="search"]'))pcSearchState()});

const pcTrackerRender=renderInner;
renderInner=function(){
 const section=$('#v-to-review'),show=S.view==='to-review',wasHidden=section.hidden;
 const fcSection=$('#v-fit-checks'),fcShow=S.view==='fit-checks';
 pcTrackerRender();
 section.hidden=!show;
 if(fcSection)fcSection.hidden=!fcShow;
 if(show&&wasHidden&&$('#to-review-tab')?.disabled===false)pcReviewReenter();
 if(fcShow&&typeof renderFitChecksDraftView==='function')renderFitChecksDraftView();
};

function pcReviewInit(){
 const tab=document.createElement('button');
 tab.type='button';
 // Keep space for the tab so availability cannot shift other click targets.
 tab.style.visibility='hidden';
 tab.disabled=true;
 tab.dataset.v='to-review';
 tab.id='to-review-tab';
 tab.setAttribute('role','tab');
 tab.setAttribute('aria-controls','v-to-review');
 tab.setAttribute('aria-selected','false');
 tab.title='To review';
 tab.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="22 12 16 12 14 15 10 15 8 12 2 12"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/></svg>';
 const label=document.createElement('span');
 label.className='l';
 label.textContent='To review';
 tab.append(label);
 tab.onclick=()=>{S.view='to-review';render()};
 $('.seg').append(tab);
 return tab;
}

async function pcReviewCheck(tab){
 try{await pcFetch('/api/to-review')}
 catch{
  if(S.view==='to-review'){S.view='overview';render()}
  return;
 }
 tab.disabled=false;
 tab.style.visibility='';
 if(S.view==='to-review'&&!$('#v-to-review').hidden)pcReviewRefresh();
}

const REVIEW_FILTERS={
 years_minimum:'Minimum years asked',years_maximum:'Maximum years asked',
 title_drop:'Drop titles containing',title_keep:'Keep titles containing',place_words:'Places containing'
};
const REVIEW_FIT_LABELS={fit:'Fit',stretch:'Stretch',not_checked:'Not checked yet',out_of_reach:'Out of reach'};

let PC_REVIEW_AGENT='';
/* Who may draw, so that a late reply can never overwrite newer state:
   read: only the newest list read draws; a superseded one returns having touched nothing.
   write: counts save replies; a read that was in flight across one is read again.
   saving, shown: one save at a time, and no next answer until the screen shows the last one.
   notice: the last confirmed outcome, kept until a list shows it.
   unsure: note boxes ('' is the bulk one, else the job) whose note went out without a full confirmation.
   drafts, picked, answered: what the user typed, selected and was told, by job, so a redraw keeps it. */
const PC_REVIEW={read:0,reading:false,write:0,shown:0,saving:false,settled:null,release:null,unsure:new Map(),order:[],data:null,notice:'',heading:0,
 drafts:new Map(),picked:new Set(),answered:new Map()};

function pcReviewCount(){
 const message=PC_REVIEW.notice;
 if(!PC_REVIEW.reading)PC_REVIEW.notice='';
 const left=$('#to-review-jobs').querySelectorAll('article:not([data-answered])').length;
 $('#to-review-status').textContent=(message?message+' ':'')+(left===1?'1 job left to review.':left+' jobs left to review.')+PC_REVIEW_AGENT;
 // An unconfirmed bulk note stays on screen even when no job is left to send it with.
 $('#to-review-bulk').hidden=!left&&!PC_REVIEW.unsure.has('');
}

const pcReviewBusy=()=>PC_REVIEW.saving||PC_REVIEW.shown<PC_REVIEW.write;

/* aria-disabled rather than disabled: a disabled button drops keyboard focus. Reading again is always safe. */
function pcReviewLock(){
 for(const button of $('#v-to-review').querySelectorAll('button:not([data-key="list|retry"])')){
  if(pcReviewBusy())button.setAttribute('aria-disabled','true');else button.removeAttribute('aria-disabled');
 }
 // Notes stay as sent while a save is out; read-only keeps focus, unlike disabled.
 for(const input of $('#v-to-review').querySelectorAll('input[name="reason"],#to-review-note'))input.readOnly=pcReviewBusy();
}

/* Every control that a redraw replaces carries data-key, so the user can be put back on it. */
function pcReviewKeys(box,owner){
 for(const element of box.querySelectorAll('[data-part]'))element.dataset.key=owner+'|'+element.dataset.part;
}
/* Focus moves for one reason only: the control the user is on went away, removed or hidden.
   No request remembers where focus should go, so no late reply can pull it anywhere. */
function pcReviewHeld(){
 const at=document.activeElement;
 if(!$('#v-to-review').contains(at))return null;
 return {element:at,key:at.dataset.key,start:at.selectionStart,end:at.selectionEnd};
}
function pcReviewFocusStatus(){const status=$('#to-review-status');status.tabIndex=-1;status.focus()}
function pcReviewKeep(held,preferred){
 if(!held||![held.element,document.body].includes(document.activeElement))return;
 const gone=element=>!element||!element.isConnected||element.disabled||!!element.closest('[hidden]');
 if(!gone(held.element))return;
 const find=key=>Array.from($('#v-to-review').querySelectorAll('[data-key]')).find(element=>element.dataset.key===key);
 const key=held.key||'';
 const target=preferred||find(key)||find(key.slice(0,key.lastIndexOf('|'))+'|result');
 if(gone(target))return pcReviewFocusStatus();
 target.focus();
 if(held.start!=null&&target.setSelectionRange)target.setSelectionRange(held.start,held.end);
}

const PC_ELIGIBILITY={no_restriction_found:['g','No restriction found in the posting'],
 eligible:['g','No restriction found in the posting'],needs_review:['a','Eligibility needs review'],
 likely_ineligible:['r','Likely ineligible']};

/* The one place a card's state, date certainty, eligibility and result are worded.
   Eligibility is only what the row says; with no verdict, no state may claim one. */
function pcReviewState(job,answer){
 const unsure=job.date_confirmed===false,found=job.eligibility||{};
 const known=Object.hasOwn(PC_ELIGIBILITY,found.outcome);
 const [verdictTone,verdict]=known?PC_ELIGIBILITY[found.outcome]:['','Eligibility not confirmed'];
 const [tone,chip,note]=answer==='yes'?['g','In tracker','']:answer==='no'?['','Skipped','']:
  job.pending_yes?['a','Save not finished','Adding this job was started but not completed. It may already be in your tracker. Finish adding it; no second entry is created.']:
  unsure?['a','Needs review','']:[verdictTone,verdict,''];
 return {tone,chip,
  noteTone:unsure||(!answer&&job.pending_yes)?'a':'',
  note:[note,unsure?(job.date_note||'Date not confirmed by employer')+'.':'',
   answer?'':'Check location and work authorization in the posting.'].filter(Boolean).join(' '),
  posted:`Posted <time datetime="${esc(job.posted_on)}">${esc(job.posted_on)}</time>${unsure?' (date not confirmed)':''}`,
  eligibility:chip!==verdict||known&&(found.reason||found.evidence)?{label:verdict,reason:known?found.reason||'':'',evidence:known?found.evidence||'':''}:null,
  result:answer==='yes'?'In your tracker.':answer==='no'?
   'Skipped. Skipping adds nothing to your tracker, and it won’t be listed for review again.':''};
}

/* Visa, relocation and sponsorship wording exactly as the row carries it. The queue never judges: it lists
   each [kind, excerpt, field] the engine sent with the engine's own labels, under neutral headings. With no
   kind there is no label; relocation_status is shown as sent and chooses no heading or colour. */
function pcReviewWording(heading,reasons,fallback){
 const rows=(Array.isArray(reasons)?reasons:[]).map(entry=>{
  const [kind,excerpt,field]=Array.isArray(entry)?entry:[null,entry,null];
  return [kind?esc(kind)+(field?' ('+esc(field)+')':''):'',esc(excerpt)].filter(Boolean).join(' · ');
 }).filter(Boolean);
 if(!rows.length&&fallback)rows.push(esc(fallback));
 return rows.length?`<p><strong>${heading}</strong></p><ul class="review-wording">${rows.map(row=>`<li>${row}</li>`).join('')}</ul>`:'';
}
function pcReviewSupport(job){
 return `${job.sponsorship_note?`<p>${esc(job.sponsorship_note)}</p>`:''}
  ${pcReviewWording('Visa or work-permit wording from the posting',job.visa_reasons,job.visa_evidence)}
  ${pcReviewWording('Relocation wording from the posting',job.relocation_reasons,'')}
  ${job.relocation_status?`<p>Relocation status: ${esc(job.relocation_status)}</p>`:''}`;
}

/* One builder for open, pending and answered cards. */
function pcReviewCard(job){
 const answer=PC_REVIEW.answered.get(job.identity)?.choice,view=pcReviewState(job,answer);
 const card=document.createElement('article');
 card.className='review-posting';
 card.dataset.identity=job.identity;
 if(job.pending_yes)card.dataset.pending='';
 if(answer)card.dataset.answered=answer;
 card.reviewJob=job;
 const link=pcExactLink(job.link),source=pcExactLink(job.source_link),evidence=pcExactLink(job.evidence_url);
 const found=esc(job.found_by || 'Employer search'),heading='review-job-'+PC_REVIEW.heading++;
 const queue=job.queue==='foreign'?'Foreign review':job.queue==='home'?'Home review':'';
 const verdict=view.eligibility;
 const unsure=PC_REVIEW.unsure.has(job.identity),sent=PC_REVIEW.drafts.get(job.identity)||'';
 const outside=(href,text,part)=>`<a href="${esc(href)}" target="_blank" rel="noopener noreferrer" data-part="${part}">${text} <span class="sr">(opens a new tab)</span></a>`;
 card.innerHTML=`<div class="review-head"><h2 id="${heading}">${esc(job.title)} · ${esc(job.company)}</h2>
   <span class="chip ${view.tone}">${view.chip}</span></div>
  <p>${queue?`<strong>${queue}</strong> · `:''}${esc(job.place_text || 'Location not stated')} · ${view.posted}</p>
  ${view.note?`<p class="review-state-note ${view.noteTone}">${esc(view.note)}</p>`:''}
  ${verdict?`<div class="review-eligibility"><p><strong>${verdict.label}</strong>${verdict.reason?' · '+esc(verdict.reason):''}</p>${
   verdict.evidence?`<blockquote>${esc(verdict.evidence)}</blockquote>`:''}</div>`:''}
  <ul class="review-why" aria-label="Why this job is here">
   <li>Found by ${source?`<a href="${esc(source)}" target="_blank" rel="noopener noreferrer" data-part="source">${found}</a>`:esc(job.found_by || 'Employer search')}${job.pending_yes?'.':'; the title matches a role in your profile.'}</li>
   ${job.agent_reason?`<li>Search agent’s reason: ${esc(job.agent_reason)}</li>`:''}
   ${job.fit_check?`<li>Fit check: <strong>${esc(REVIEW_FIT_LABELS[job.fit_check])}</strong>${job.fit_check==='not_checked'?'':' · '+esc(job.fit_reason)}</li>`:''}
   ${job.repost_note?`<li>${esc(job.repost_note)}</li>`:''}
  </ul>
  ${pcReviewSupport(job)}
  ${link||evidence&&evidence!==link?`<p class="review-links">${link?outside(link,'Open posting','open'):''}
   ${evidence&&evidence!==link?outside(evidence,'Open evidence link','evidence'):''}</p>`:''}
  ${answer?'':`<label class="review-select"><input type="checkbox" class="review-check" data-part="check"> Select<span class="sr"> ${esc(job.title)} at ${esc(job.company)} for a bulk action</span></label>
  <form class="review-actions">
   <label>Note if you skip (optional) <input class="inp" name="reason" maxlength="500" data-part="note"></label>
   <button class="btn" type="submit" value="yes" aria-describedby="${heading}" data-part="yes">${job.pending_yes?'Finish adding':'Add to tracker'}</button>
   <button class="btn ghost" type="submit" value="no" aria-describedby="${heading}" data-part="no" ${job.pending_yes?'disabled':''}>Skip</button>
  </form>
  <p class="review-state-note a" data-unsure ${unsure?'':'hidden'}>Not confirmed: this note may already be saved. Edit it, or choose to use it again, before skipping.
   <button class="btn ghost" type="button" data-part="confirm">Use this note again</button></p>`}
  ${answer&&unsure?`<p class="review-state-note a">Your note, not confirmed as saved: “${esc(sent)}”</p>`:''}
  <p class="review-result" tabindex="-1" data-part="result" ${answer?'':'hidden'}>${view.result}</p>`;
 pcReviewKeys(card,job.identity);
 if(answer)return card;
 const form=card.querySelector('form'),check=card.querySelector('.review-check');
 check.value=job.identity;
 check.checked=PC_REVIEW.picked.has(job.identity);
 check.onchange=()=>{if(check.checked)PC_REVIEW.picked.add(job.identity);else PC_REVIEW.picked.delete(job.identity)};
 form.elements.reason.value=PC_REVIEW.drafts.get(job.identity)||'';
 const mark=card.querySelector('[data-unsure]'),trust=()=>{PC_REVIEW.unsure.delete(job.identity);mark.hidden=true};
 form.elements.reason.oninput=()=>{PC_REVIEW.drafts.set(job.identity,form.elements.reason.value);trust()};
 mark.querySelector('button').onclick=()=>{
  if(pcReviewBusy())return;
  const held=pcReviewHeld();
  trust();
  pcReviewKeep(held,form.elements.reason);
 };
 // Enter in the note must not pick an answer for the owner.
 form.elements.reason.onkeydown=event=>{if(event.key==='Enter')event.preventDefault()};
 form.onsubmit=event=>{
  event.preventDefault();
  if(!event.submitter)return;
  const choice=event.submitter.value;
  pcReviewSave('answer',{choice,identities:[job.identity],reason:choice==='no'?form.elements.reason.value.trim():''});
 };
 return card;
}

/* A note is used up only when a full reply confirms the request that carried it. After a lost or partial
   reply it stays, unconfirmed, and nothing sends it again until the user edits it or chooses to. */
function pcReviewSettle(payload,result,bulk,titles){
 if(!payload.reason)return; // Add, filter and restore carry no note.
 const box=bulk?'':payload.identities[0];
 if(result?.answered!==payload.identities.length)PC_REVIEW.unsure.set(box,titles);
 else{
  PC_REVIEW.unsure.delete(box);
  if(bulk)$('#to-review-note').value='';else PC_REVIEW.drafts.delete(box);
 }
 pcReviewMarks();
}

/* Marks show as soon as the reply lands, before any list read. The bulk mark names the jobs it was sent with. */
function pcReviewMarks(){
 const titles=PC_REVIEW.unsure.get(''),mark=$('#to-review-note-unsure');
 mark.hidden=!titles;
 for(const card of $('#to-review-jobs').querySelectorAll('article[data-identity]')){
  const own=card.querySelector('[data-unsure]');
  if(own)own.hidden=!PC_REVIEW.unsure.has(card.dataset.identity);
 }
 mark.querySelector('span').textContent=titles?`Not confirmed: this note was sent with ${titles.join(', ')} and may already be saved. Edit it, or choose to use it again, before skipping.`:'';
}

/* A fully confirmed answer: redraw those cards where they are. Any list read still out is read again
   afterwards and keeps these results in place (pcReviewDraw). */
function pcReviewAnswered(identities,choice){
 const jobs=$('#to-review-jobs'),held=pcReviewHeld();
 let first=null,own=null;
 for(const card of Array.from(jobs.querySelectorAll('article[data-identity]'))){
  const identity=card.dataset.identity;
  if(!identities.includes(identity))continue;
  PC_REVIEW.answered.set(identity,{choice,job:card.reviewJob});
  PC_REVIEW.picked.delete(identity);
  // The answer removes the form and the checkbox; focus on either belongs on that card's result.
  const mine=!!held&&card.contains(held.element)&&!!held.element.closest('form,.review-select');
  const next=pcReviewCard(card.reviewJob);
  card.replaceWith(next);
  const result=next.querySelector('.review-result');
  if(mine)own=result;
  first=first||result;
 }
 PC_REVIEW.shown=PC_REVIEW.write;
 pcReviewCount();
 pcReviewLock();
 // A bulk control that hid with the last open job hands over to the first answer.
 pcReviewKeep(held,own||(held&&!held.key?first:null));
}

/* Reopening the view starts from the list again: earlier results are not carried over. */
function pcReviewReenter(){
 PC_REVIEW.answered.clear();
 return pcReviewRefresh();
}

async function pcReviewSave(path,payload,note='',bulk=false){
 if(pcReviewBusy())return;
 if(payload.reason&&PC_REVIEW.unsure.has(bulk?'':payload.identities[0])){
  $('#to-review-status').textContent='Nothing was sent. That note isn’t confirmed: edit it or choose “Use this note again”.';
  return;
 }
 const titles=(payload.identities||[]).map(id=>
  Array.from($('#to-review-jobs').querySelectorAll('article[data-identity]')).find(card=>card.dataset.identity===id)?.reviewJob.title||id);
 PC_REVIEW.saving=true;
 PC_REVIEW.settled=new Promise(resolve=>{PC_REVIEW.release=resolve});
 pcReviewLock();
 let result,failure=null;
 try{
  result=await pcFetch('/api/to-review/'+path,{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify(payload)});
 }catch(error){failure=error}
 PC_REVIEW.saving=false;
 // Any list read still in flight may predate this save.
 PC_REVIEW.write++;
 PC_REVIEW.release();
 pcReviewSettle(payload,result,bulk,titles);
 if(path!=='answer'){
  // A lost reply may still have been committed, so only a fresh list ends the hold.
  if(failure)PC_REVIEW.notice='Couldn’t confirm that change: '+failure.message;
  else PC_REVIEW.notice=path==='restore'?'Job restored to review.':'Filter choice saved.';
 }else if(failure){
  PC_REVIEW.notice='Couldn’t confirm that save: '+failure.message+note;
 }else if(result.answered===payload.identities.length){
  PC_REVIEW.notice=(result.answered===1?'1 answer saved.':result.answered+' answers saved.')+note;
  if(PC_REVIEW.data)return pcReviewAnswered(payload.identities,payload.choice);
 }else{
  // Another tab or an earlier try answered some of these, possibly differently.
  PC_REVIEW.notice=(result.answered?`${result.answered} of ${payload.identities.length} answers saved; the rest were already answered.`:
   'Already answered earlier. Nothing changed.')+note;
 }
 return pcReviewRefresh();
}

const SOURCE_STATES={blocked:'Blocked',unavailable:'Unavailable',incomplete:'Not fully read',quiet:'Quiet',ok:'Read'};

function pcSourceHealth(sources){
 let box=$('#to-review-sources');
 if(!box){
  if(!sources.length)return;
  box=document.createElement('details');
  box.id='to-review-sources';
  $('#to-review-status').after(box);
 }
 box.hidden=!sources.length;
 const count=state=>sources.filter(source=>source.state===state).length;
 const summary=Object.keys(SOURCE_STATES).filter(count).map(state=>`${count(state)} ${SOURCE_STATES[state].toLowerCase()}`);
 const rank=source=>Object.keys(SOURCE_STATES).indexOf(source.state);
 box.innerHTML=`<summary>Sources in the last search: ${esc(summary.join(', '))}</summary><ul class="plain">${
  [...sources].sort((a,b)=>rank(a)-rank(b)).map(source=>`<li><strong>${esc(SOURCE_STATES[source.state])}</strong> · ${esc(source.source)}: ${
   esc(source.state==='quiet'?'reached, no postings.':source.state==='ok'?source.found+' found.':source.reason)}</li>`).join('')}</ul>`;
}

/* Read the list and draw it. */
async function pcReviewRefresh(){
 const load=++PC_REVIEW.read;
 const status=$('#to-review-status'),jobs=$('#to-review-jobs');
 PC_REVIEW.reading=true;
 status.textContent='Loading jobs…';
 jobs.setAttribute('aria-busy','true');
 let data,failure,seen;
 do{
  seen=PC_REVIEW.write;
  data=failure=null;
  try{data=await pcFetch('/api/to-review')}catch(error){failure=error}
  if(load!==PC_REVIEW.read)return;
  // While a save is out its reply decides what the screen shows, so a read waits for it and is then read again.
  if(PC_REVIEW.saving){await PC_REVIEW.settled;if(load!==PC_REVIEW.read)return}
 }while(seen!==PC_REVIEW.write);
 PC_REVIEW.reading=false;
 const held=pcReviewHeld();
 try{
  if(failure)throw failure;
  pcReviewDraw(data);
 }catch(error){pcReviewFailed(error)}
 PC_REVIEW.shown=seen;
 pcReviewLock();
 pcReviewKeep(held);
}

function pcReviewFailed(error){
 const status=$('#to-review-status'),jobs=$('#to-review-jobs');
 jobs.removeAttribute('aria-busy');
 PC_REVIEW.data=null;
 $('#to-review-filtered').hidden=true;$('#to-review-filtered-jobs').replaceChildren();
 $('#to-review-bulk').hidden=true;$('#to-review-filters').hidden=true;
 status.textContent=(PC_REVIEW.notice?PC_REVIEW.notice+' ':'')+'Couldn’t load the review list. '+error.message;
 const retry=document.createElement('button');
 retry.type='button';
 retry.className='btn ghost';
 retry.textContent='Try again';
 retry.dataset.key='list|retry';
 retry.onclick=()=>pcReviewRefresh();
 // Confirmed results are facts, not stale controls: they stay under the Try again button.
 jobs.replaceChildren(retry,...Array.from(PC_REVIEW.answered.values(),entry=>pcReviewCard(entry.job)));
}

function pcReviewDraw(data){
 const jobs=$('#to-review-jobs');
 jobs.removeAttribute('aria-busy');
 const filters=$('#to-review-filters'),suggestions=$('#to-review-suggestions');
 const filtered=$('#to-review-filtered'),filteredJobs=$('#to-review-filtered-jobs');
 PC_REVIEW.data=data;
 // A job the list still carries is open again; the list wins.
 for(const job of data.jobs)PC_REVIEW.answered.delete(job.identity);
 PC_REVIEW_AGENT=data.agent_status?' Search agent: '+data.agent_status:'';
 pcSourceHealth(data.sources||[]);
 const health=$('#to-review-sources summary');
 if(health)health.dataset.key='list|sources';
 // Results the list no longer carries stay where they were until the view is reopened.
 const cards=data.jobs.map(job=>pcReviewCard(job)),rank=identity=>PC_REVIEW.order.indexOf(identity);
 for(const [identity,entry] of PC_REVIEW.answered){
  const card=pcReviewCard(entry.job),at=cards.findIndex(other=>rank(other.dataset.identity)>rank(identity));
  if(at<0)cards.push(card);else cards.splice(at,0,card);
 }
 PC_REVIEW.order=cards.map(card=>card.dataset.identity);
 jobs.replaceChildren(...cards);
 // An unconfirmed card note whose job left the list is still the user's words: keep it on screen.
 for(const [identity,titles] of PC_REVIEW.unsure){
  if(!identity||PC_REVIEW.order.includes(identity))continue;
  const left=document.createElement('p');
  left.className='review-state-note a';
  left.textContent=`Your note for ${titles[0]}, not confirmed as saved: “${PC_REVIEW.drafts.get(identity)||''}”`;
  jobs.append(left);
 }
 suggestions.replaceChildren();
 filters.hidden=!data.suggestions.length;
 pcReviewCount();
 if(!data.jobs.length){
  const empty=document.createElement('p');
  empty.className='mut';
  empty.textContent='Nothing to review right now. New matches appear here after a search.';
  jobs.append(empty);
 }
 const dropped=data.filtered_out||[];
 filtered.querySelector('summary').textContent=`Filtered out (${dropped.length})`;
 filteredJobs.replaceChildren();
 // A filtered-out row may have no identity and may repeat another, so its key is what it shows plus which copy.
 const copies=new Map();
 for(const job of dropped){
  const card=document.createElement('article');
  card.className='review-posting';
  const link=pcExactLink(job.link);
  card.innerHTML=`<h2>${esc(job.title)} · ${esc(job.company)}</h2>
   <p>${job.fit_check==='out_of_reach'?'<strong>Out of reach</strong> · ':''}${esc(job.reason)}</p>
   ${link?`<p><a href="${esc(link)}" target="_blank" rel="noopener noreferrer" data-part="open">Open posting <span class="sr">(opens a new tab)</span></a></p>`:''}`;
  if(job.fit_check==='out_of_reach'){
   const restore=document.createElement('button');
   restore.className='btn ghost';
   restore.type='button';
   restore.textContent='Restore to review';
   restore.dataset.part='restore';
   restore.onclick=()=>pcReviewSave('restore',{identity:job.identity});
   card.append(restore);
  }
  const row=job.identity||JSON.stringify([job.link,job.title,job.company,job.reason]),copy=copies.get(row)||0;
  copies.set(row,copy+1);
  pcReviewKeys(card,'filtered:'+row+'#'+copy);
  filteredJobs.append(card);
 }
 filtered.hidden=false;
 for(const filter of data.suggestions){
  const card=document.createElement('article');
  card.className='review-posting';
  const heading=document.createElement('h3'),reason=document.createElement('p'),actions=document.createElement('div');
  heading.textContent=(REVIEW_FILTERS[filter.kind]||filter.kind)+': '+filter.value;
  reason.textContent=filter.why;
  actions.className='review-actions';
  const buttons=filter.state==='approved'?[['undo','Undo approval']]:[['approve','Approve'],['reject','Reject']];
  for(const [action,label] of buttons){
   const button=document.createElement('button');
   button.type='button';
   button.className='btn ghost';
   button.textContent=label;
   button.dataset.part=action;
   button.onclick=()=>pcReviewSave('filter',{id:filter.id,action});
   actions.append(button);
  }
  card.append(heading,reason,actions);
  pcReviewKeys(card,'filter:'+filter.id);
  suggestions.append(card);
 }
}

$('#to-review-note').addEventListener('input',()=>{if(PC_REVIEW.unsure.delete(''))pcReviewMarks()});
$('#to-review-note-unsure button').addEventListener('click',()=>{
 if(pcReviewBusy())return;
 const held=pcReviewHeld();
 PC_REVIEW.unsure.delete('');
 pcReviewMarks();
 pcReviewKeep(held,$('#to-review-note'));
});

$('#to-review-bulk').addEventListener('click',event=>{
 const choice=event.target.closest('[data-review-bulk]')?.dataset.reviewBulk;
 if(!choice||pcReviewBusy())return;
 let identities=Array.from(document.querySelectorAll('.review-check:checked'),input=>input.value);
 if(!identities.length){$('#to-review-status').textContent='Select at least one job first.';return}
 // The server rejects a whole skip that includes a started Add, so leave those out and say so.
 let note='';
 if(choice==='no'){
  const pending=new Set(Array.from(document.querySelectorAll('#to-review-jobs article[data-pending]'),card=>card.dataset.identity));
  const kept=identities.filter(id=>!pending.has(id));
  if(kept.length<identities.length)note=' Not skipped: a job whose add was started. Use Finish adding.';
  identities=kept;
  if(!identities.length){$('#to-review-status').textContent=note.trim();return}
 }
 pcReviewSave('answer',{choice,identities,reason:choice==='no'?$('#to-review-note').value.trim():''},note,true);
});

/* Floating Settings popup (/api/agent-settings) keeping current page in view behind a blurred backdrop. */
let PC_SETTINGS_SAVED=null,PC_SETTINGS_MODEL_REQ=0,PC_SETTINGS_BUSY=false,PC_SETTINGS_AUTH_TAB=null,PC_SETTINGS_TRIGGER=null;
function ensureSettingsDialog(){
 let dlg=$('#settingsDlg');
 if(dlg)return dlg;
 dlg=document.createElement('dialog');
 dlg.id='settingsDlg';
 dlg.setAttribute('aria-labelledby','pc-settings-title');
 dlg.innerHTML=`<div class="pc-settings-head">
   <div class="pc-settings-head-t">
    <h2 id="pc-settings-title">Search agent settings</h2>
    <p id="pc-s-engine" class="pc-settings-sub">Loading settings…</p>
   </div>
   <button type="button" class="btn ghost icon pc-settings-close" id="pc-s-close" aria-label="Close settings">${IC.close}</button>
  </div>
  <div class="pc-settings-body">
   <p id="pc-s-status" class="banner n" role="status" aria-live="polite" hidden></p>
   <section class="pc-settings-card">
    <h3>AI provider</h3>
    <form id="pc-s-provider-form">
     <label class="f" for="pc-s-provider">Provider for agent search and scheduled judging
      <select class="inp" id="pc-s-provider"><option value="">Automatic</option><option value="codex">Codex</option><option value="claude">Claude</option></select>
     </label>
     <div class="pc-s-row"><button type="submit" class="btn" disabled>Save provider</button></div>
    </form>
   </section>
   <section class="pc-settings-card pc-s-openai">
    <h3>Payment method</h3>
    <form id="pc-s-prefs">
     <label class="f" for="pc-s-mode">Pay with
      <select class="inp" id="pc-s-mode"><option value="api_key">API key</option><option value="plan">ChatGPT plan</option></select>
     </label>
     <label class="f" for="pc-s-model">Model
      <select class="inp" id="pc-s-model"><option value="">Automatic</option></select>
     </label>
     <p id="pc-s-model-note" class="pc-s-note" hidden></p>
     <div class="pc-s-row"><button type="submit" class="btn" disabled>Save payment method and model</button></div>
    </form>
   </section>
   <section class="pc-settings-card pc-s-openai">
    <h3>OpenAI API key</h3>
    <p id="pc-s-key-state" class="pc-s-note"></p>
    <form id="pc-s-api-key">
     <label class="f" for="pc-s-key">OpenAI API key
      <input class="inp" id="pc-s-key" type="password" autocomplete="off" spellcheck="false" maxlength="515" placeholder="sk-…" required>
     </label>
     <div class="pc-s-row">
      <button type="submit" class="btn" disabled>Save or replace key</button>
      <button type="button" class="btn ghost" id="pc-s-remove-key" disabled>Remove key</button>
     </div>
    </form>
   </section>
   <section class="pc-settings-card pc-s-openai">
    <h3>ChatGPT plan</h3>
    <p class="pc-s-note">Sign in with ChatGPT works only from the browser on the PC that runs Job Search HQ.</p>
    <p id="pc-s-plan-state" class="pc-s-note"></p>
    <div class="pc-s-row">
     <button type="button" class="btn" id="pc-s-authorize" disabled>Sign in with ChatGPT</button>
     <button type="button" class="btn ghost" id="pc-s-signout" disabled>Sign out of ChatGPT</button>
    </div>
   </section>
  </div>`;
 document.body.append(dlg);
 $('#pc-s-close').onclick=()=>dlg.close();
 dlg.addEventListener('click',e=>{if(e.target===dlg)dlg.close()});
 dlg.addEventListener('close',()=>{
  if(PC_SETTINGS_TRIGGER&&PC_SETTINGS_TRIGGER.isConnected)PC_SETTINGS_TRIGGER.focus({preventScroll:true});
  PC_SETTINGS_TRIGGER=null;
 });
 $('#pc-s-mode').onchange=pcSettingsModels;
 $('#pc-s-provider-form').onsubmit=e=>{e.preventDefault();pcSettingsUpdate('/provider',{provider:$('#pc-s-provider').value||null},'AI provider saved.')};
 $('#pc-s-prefs').onsubmit=e=>{e.preventDefault();pcSettingsUpdate('/preferences',{mode:$('#pc-s-mode').value,model:$('#pc-s-model').value},'Payment method and model saved.')};
 $('#pc-s-api-key').onsubmit=e=>{
  e.preventDefault();
  const key=$('#pc-s-key').value.trim();
  $('#pc-s-key').value='';
  pcSettingsUpdate('/key',{key},'API key saved.');
 };
 $('#pc-s-remove-key').onclick=()=>pcSettingsUpdate('/key',{key:''},'API key removed.');
 $('#pc-s-signout').onclick=()=>pcSettingsUpdate('/sign-out',{},'Signed out of ChatGPT.');
 $('#pc-s-authorize').onclick=async()=>{
  if(PC_SETTINGS_BUSY)return;
  PC_SETTINGS_AUTH_TAB=window.open('about:blank','_blank');
  if(!PC_SETTINGS_AUTH_TAB){setSettingsStatus('Allow pop-ups for this page to sign in with ChatGPT.',true);return}
  PC_SETTINGS_AUTH_TAB.opener=null;
  PC_SETTINGS_BUSY=true;
  try{
   const data=await pcFetch('/api/agent-settings/authorize',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
   PC_SETTINGS_AUTH_TAB.location.replace(data.url);
   setSettingsStatus('Finish sign-in in the new tab, then return here.');
  }catch(error){
   PC_SETTINGS_AUTH_TAB.close();PC_SETTINGS_AUTH_TAB=null;
   setSettingsStatus(error.message,true);
  }finally{PC_SETTINGS_BUSY=false}
 };
 window.addEventListener('focus',()=>{
  if(PC_SETTINGS_AUTH_TAB&&!PC_SETTINGS_BUSY){
   pcFetch('/api/agent-settings').then(view=>{
    if(!view.signed_in)return;
    pcSettingsRender(view);
    PC_SETTINGS_AUTH_TAB=null;
    setSettingsStatus('Connected to ChatGPT.');
   }).catch(error=>setSettingsStatus(error.message,true));
  }
 });
 return dlg;
}
function setSettingsStatus(msg,err=false){
 const el=$('#pc-s-status');if(!el)return;
 el.hidden=!msg;
 el.className=err?'banner':'banner n';
 el.textContent=msg||'';
}
async function pcSettingsModels(){
 if(!PC_SETTINGS_SAVED)return;
 const rev=++PC_SETTINGS_MODEL_REQ,mode=$('#pc-s-mode').value,select=$('#pc-s-model'),note=$('#pc-s-model-note');
 select.replaceChildren(new Option('Automatic',''));
 note.textContent='';note.hidden=true;
 let listed;
 if(mode==='api_key')listed=PC_SETTINGS_SAVED.priced_models;
 else if(PC_SETTINGS_SAVED.signed_in){
  note.textContent='Loading models…';note.hidden=false;
  try{
   const data=await pcFetch('/api/agent-settings/models');
   if(rev!==PC_SETTINGS_MODEL_REQ)return;
   listed=data.models;
   const msg=data.note||(!listed.length?'Your plan has no listed models.':'');
   note.textContent=msg;note.hidden=!msg;
  }catch(error){if(rev===PC_SETTINGS_MODEL_REQ){note.textContent=error.message;note.hidden=false}}
 }
 if(!listed||rev!==PC_SETTINGS_MODEL_REQ)return;
 for(const slug of listed)select.add(new Option(slug,slug));
 if(mode===PC_SETTINGS_SAVED.mode&&listed.includes(PC_SETTINGS_SAVED.model))select.value=PC_SETTINGS_SAVED.model;
}
function pcSettingsRender(view){
 PC_SETTINGS_SAVED=view;
 let desc='The search agent is enabled.';
 if(!view.enabled)desc='The search agent is off in the installation settings.';
 else if(view.provider==='claude')desc='Claude Code model '+view.claude_model+'. Sign in to Claude Code on the PC that runs Job Search HQ.';
 else if(view.mode==='plan'&&!view.signed_in)desc='The search agent is off until you sign in with ChatGPT.';
 else if(view.mode==='api_key'&&!view.key_hint)desc='The search agent is off until you save an OpenAI API key.';
 if(!view.provider)desc+=' Choose a provider or connect one account to use Automatic.';
 $('#pc-s-engine').textContent=desc;
 $('#pc-s-provider').disabled=false;
 $('#pc-s-provider').value=view.explicit_provider||'';
 $('#pc-s-provider-form [type=submit]').disabled=false;
 $$('.pc-s-openai').forEach(section=>{section.hidden=view.provider==='claude'});
 if(view.provider==='claude'){PC_SETTINGS_MODEL_REQ++;return}
 $('#pc-s-key-state').textContent=view.key_hint?'Saved key '+view.key_hint:'No API key saved.';
 $('#pc-s-plan-state').textContent=view.signed_in?'Connected to ChatGPT.':'Signed out of ChatGPT.';
 $('#pc-s-mode').value=view.mode;
 $('#pc-s-remove-key').disabled=!view.key_hint;
 $('#pc-s-signout').disabled=!view.signed_in;
 $('#pc-s-prefs [type=submit]').disabled=false;
 $('#pc-s-api-key [type=submit]').disabled=false;
 $('#pc-s-authorize').disabled=false;
 $$('#settingsDlg select,#settingsDlg input').forEach(el=>{el.disabled=false});
 pcSettingsModels();
}
async function pcSettingsUpdate(action,payload,msg){
 if(PC_SETTINGS_BUSY)return;
 PC_SETTINGS_BUSY=true;
 try{
  const view=await pcFetch('/api/agent-settings'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  pcSettingsRender(view);
  setSettingsStatus(msg);
 }catch(error){setSettingsStatus(error.message,true)}
 finally{PC_SETTINGS_BUSY=false}
}
async function openPcSettings(trigger){
 PC_SETTINGS_TRIGGER=trigger||document.activeElement;
 const dlg=ensureSettingsDialog();
 setSettingsStatus('');
 $('#pc-s-engine').textContent='Loading settings…';
 $$('#settingsDlg button[type=submit],#pc-s-remove-key,#pc-s-signout,#pc-s-authorize,#settingsDlg select,#settingsDlg input').forEach(el=>{el.disabled=true});
 if(!dlg.open)dlg.showModal();
 $('#pc-s-close')?.focus({preventScroll:true});
 try{
  const view=await pcFetch('/api/agent-settings');
  pcSettingsRender(view);
 }catch(error){
  $('#pc-s-engine').textContent='Configure your AI provider, payment method, and ChatGPT account.';
  setSettingsStatus(error.message,true);
 }
}

/* Frontend draft preview section: Fit checks (queued "Check fit and create CV" roles + tailored CVs).
   Cleanly isolated with fitChecksDraft* helpers for straightforward backend endpoint wiring later. */
const FC_DRAFT_STATE={filter:'all',selected:''};
let FC_DRAFT_WRAPPED_POSTINGS=false;
function fitChecksDraftStarSvg(){
 return '<svg viewBox="0 0 24 24" width="21" height="21" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>';
}
function fitChecksDraftQueue(){
 const raw=typeof store!=='undefined'&&store.get?store.get('fitCheckDraftQueue',[]):[];
 return Array.isArray(raw)?raw:[];
}
function fitChecksDraftRecordClick(job){
 if(!job||!job._id||typeof store==='undefined'||!store.set)return;
 const entry={jobId:String(job._id),company:String(job.Company||''),title:String(job.Role||job.Title||''),clickedAt:nowISO(),source:'ui_draft_click'};
 const next=[entry,...fitChecksDraftQueue().filter(x=>x&&String(x.jobId)!==entry.jobId)].slice(0,100);
 store.set('fitCheckDraftQueue',next);
 if(S.view==='fit-checks')renderFitChecksDraftView();
}
function fitChecksDraftItems(){
 const jobsById=new Map((D&&Array.isArray(D.jobs)?D.jobs:[]).map(j=>[String(j._id),j]));
 const byKey=new Map();
 const ensureItem=(key,jobId)=>{
  if(!byKey.has(key)){
   byKey.set(key,{
    id:key,
    jobId:jobId||'',
    job:jobId?jobsById.get(String(jobId))||null:null,
    posting:null,
    cvDoc:null,
    clDoc:null,
    draftClick:null,
    timestamp:''
   });
  }
  return byKey.get(key);
 };
 for(const q of fitChecksDraftQueue()){
  if(!q||!q.jobId)continue;
  const item=ensureItem('job:'+q.jobId,String(q.jobId));
  item.draftClick=q;
  item.timestamp=String(q.clickedAt||'');
 }
 for(const d of (Array.isArray(CVS)?CVS:[])){
  if(!d||d.made_by!=='site'||!d.job_id)continue;
  const key='job:'+d.job_id;
  const item=ensureItem(key,String(d.job_id));
  if(!item.cvDoc||String(d.created||'').localeCompare(String(item.cvDoc.created||''))>0)item.cvDoc=d;
  if(!item.timestamp||String(d.created||'').localeCompare(item.timestamp)>0)item.timestamp=String(d.created||'');
 }
 for(const d of (Array.isArray(CLS)?CLS:[])){
  if(!d||d.made_by!=='site'||!d.job_id)continue;
  const key='job:'+d.job_id;
  if(byKey.has(key)){
   const item=byKey.get(key);
   if(!item.clDoc||String(d.created||'').localeCompare(String(item.clDoc.created||''))>0)item.clDoc=d;
  }
 }
 for(const p of (Array.isArray(POSTINGS)?POSTINGS:[])){
  if(!p)continue;
  const jid=p.jobId?String(p.jobId):'';
  const hasFit=!!(p.fit&&(p.fit.decision||p.fit.summary||(p.fit.matches&&p.fit.matches.length)||(p.fit.gaps&&p.fit.gaps.length)||p.fit.cv_markdown));
  const key=jid?'job:'+jid:'post:'+p._id;
  if(!hasFit&&!byKey.has(key))continue;
  const item=ensureItem(key,jid);
  if(!item.posting||String(p.createdAt||'').localeCompare(String(item.posting.createdAt||''))>0)item.posting=p;
  if(!item.timestamp||String(p.createdAt||'').localeCompare(item.timestamp)>0)item.timestamp=String(p.createdAt||'');
 }
 return Array.from(byKey.values()).map(item=>{
  const p=item.posting,fit=(p&&p.fit)||{},j=item.job;
  const judge=j&&j.judgement&&typeof j.judgement==='object'?j.judgement:null;
  const jAction=j&&typeof fitAction==='function'?fitAction(j):String(judge?.action||'');
  const jScore=j&&typeof fitScore==='function'?fitScore(j):judge?.score;
  let decision=String(fit.decision||p?.decision||'').toUpperCase();
  if(!decision&&jAction&&jAction!=='Unscored'){
   if(/apply/i.test(jAction))decision='STRONG';
   else if(/skip|reject/i.test(jAction))decision='SKIP';
   else decision='STRETCH';
  }
  const jReasons=Array.isArray(judge?.reasons)?judge.reasons:[];
  const jReqs=Array.isArray(judge?.requirements)?judge.requirements:[];
  const jNotes=Array.isArray(judge?.notes)?judge.notes:[];
  const matches=(Array.isArray(fit.matches)&&fit.matches.length)?fit.matches:[
   ...jReasons.map(r=>[r.text,r.quote?`“${r.quote}”`:''].filter(Boolean).join(' ')),
   ...jReqs.filter(r=>r.state==='supported'||r.state==='adjacent').map(r=>`${r.state==='supported'?'Supported':'Close'}: ${r.text}${r.years?' ('+r.years+')':''}`)
  ];
  const gaps=(Array.isArray(fit.gaps)&&fit.gaps.length)?fit.gaps:jReqs.filter(r=>r.state==='gap'||r.state==='unknown').map(r=>`${r.state==='gap'?'Missing':'Unclear'}: ${r.text}${r.note?' — '+r.note:''}`);
  const flags=(Array.isArray(fit.flags)&&fit.flags.length)?fit.flags:jNotes.map(n=>String(n));
  const cvEdits=Array.isArray(fit.cv_edits)?fit.cv_edits:[];
  const cvMarkdown=String(fit.cv_markdown||'').trim();
  const hasCv=!!(item.cvDoc||cvMarkdown);
  const status=hasCv?'cv':((decision||matches.length||gaps.length)?'analyzed':'queued');
  const title=String(j?.Role||j?.Title||p?.title||item.draftClick?.title||item.cvDoc?.title||'Checked role');
  const company=String(j?.Company||p?.company||item.draftClick?.company||'Company');
  const place=String(j?.Where||p?.location||'');
  const judgeSummary=judge&&Number.isFinite(jScore)?`Score ${jScore.toFixed(1)} · ${jAction}${jReasons[0]?.text?' — '+jReasons[0].text:''}`:'';
  const summary=typeof fit.summary==='string'&&fit.summary.trim()?fit.summary.trim():judgeSummary;
  return {
   ...item,
   title,company,place,decision,summary,matches,gaps,flags,cvEdits,cvMarkdown,hasCv,status,
   locationOk:fit.location_ok
  };
 }).sort((a,b)=>String(b.timestamp||'').localeCompare(String(a.timestamp||''))||a.company.localeCompare(b.company));
}
function fitChecksDraftDecisionBadge(decision,status){
 if(decision==='STRONG')return '<span class="fc-badge ok">Strong fit</span>';
 if(decision==='STRETCH')return '<span class="fc-badge warn">Stretch</span>';
 if(decision==='SKIP')return '<span class="fc-badge bad">Low fit</span>';
 if(status==='cv')return '<span class="fc-badge blue">CV created</span>';
 return '<span class="fc-badge">Queued in List</span>';
}
function renderFitChecksDraftView(){
 const root=$('#v-fit-checks');
 if(!root||root.hidden)return;
 const items=fitChecksDraftItems();
 const counts={
  all:items.length,
  cv:items.filter(x=>x.hasCv).length,
  analyzed:items.filter(x=>x.status!=='queued').length,
  queued:items.filter(x=>x.status==='queued').length
 };
 const filtered=items.filter(x=>{
  if(FC_DRAFT_STATE.filter==='cv')return x.hasCv;
  if(FC_DRAFT_STATE.filter==='analyzed')return x.status!=='queued';
  if(FC_DRAFT_STATE.filter==='queued')return x.status==='queued';
  return true;
 });
 const pool=filtered.length?filtered:items;
 let selected=pool.find(x=>x.id===FC_DRAFT_STATE.selected)||filtered[0]||null;
 if(selected)FC_DRAFT_STATE.selected=selected.id;
 const strongCount=items.filter(x=>x.decision==='STRONG').length;
 const gapCount=items.filter(x=>x.decision==='STRETCH'||x.gaps.length||x.flags.length).length;
 const listHtml=filtered.map(item=>{
  const active=selected&&selected.id===item.id?' on':'';
  return `<button type="button" class="fc-item${active}" data-fc-select="${esc(item.id)}" aria-pressed="${selected&&selected.id===item.id?'true':'false'}">
   <div class="fc-item-top">
    <span class="fc-item-title">${esc(item.title)}</span>
    ${fitChecksDraftDecisionBadge(item.decision,item.status)}
   </div>
   <div class="fc-item-co">
    <span>${esc(item.company)}</span>
    ${item.place?`<span>·</span><span>${esc(item.place)}</span>`:''}
   </div>
   <div class="fc-item-tags">
    ${item.cvDoc?'<span class="fc-badge blue">CV .docx ready</span>':(item.cvMarkdown?'<span class="fc-badge blue">CV draft ready</span>':'')}
    ${item.draftClick?'<span class="fc-badge">Checked from List</span>':''}
    ${item.matches.length?`<span class="fc-badge">${item.matches.length} matched</span>`:''}
   </div>
  </button>`;
 }).join('');
 let detailHtml='';
 if(!items.length){
  detailHtml=`<div class="fc-empty">
   <h3>No Fit checks recorded yet</h3>
   <p>Open any role in List and click “Check fit and create CV”. Every evaluated role and tailored CV will appear here with its detailed breakdown.</p>
   <button type="button" class="btn primary" data-fc-go-list="1">Open List</button>
  </div>`;
 }else if(!filtered.length){
  detailHtml=`<div class="fc-empty">
   <h3>No roles match this filter</h3>
   <p>Switch back to All to inspect the ${items.length} tracked ${items.length===1?'role':'roles'}.</p>
   <button type="button" class="btn ghost" data-fc-filter="all">Show all roles</button>
  </div>`;
 }else if(selected){
  const j=selected.job,p=selected.posting;
  const stage=String(j?.['My status']||'').trim();
  const whenText=selected.timestamp?pcDate(selected.timestamp):'';
  const locNote=selected.locationOk===true?'Location confirmed compatible':(selected.locationOk===false?'Location mismatch flagged':'');
  const docFacts=selected.cvDoc?`Generated ${esc(selected.cvDoc.file||'CV.docx')} on ${esc(pcDate(selected.cvDoc.created))}`:'';
  const excerpt=selected.cvMarkdown?selected.cvMarkdown.slice(0,1800)+(selected.cvMarkdown.length>1800?'\n…':''):'';
  detailHtml=`<article class="fc-detail" aria-label="Fit specification for ${esc(selected.title)}">
   <div class="fc-detail-head">
    <div class="fc-detail-title">
     <h3>${esc(selected.title)}</h3>
     <div class="fc-detail-meta">
      <strong>${esc(selected.company)}</strong>
      ${selected.place?`<span>·</span><span>${esc(selected.place)}</span>`:''}
      ${stage?`<span>·</span><span>Stage: ${esc(stage)}</span>`:''}
      ${whenText?`<span>·</span><span>Updated ${esc(whenText)}</span>`:''}
     </div>
    </div>
    <div class="fc-detail-actions">
     ${selected.cvDoc?`<button type="button" class="btn primary" data-pc-file="${esc(selected.cvDoc.id)}" data-kind="cv">${IC.dl}Download CV (.docx)</button>`:''}
     ${selected.cvMarkdown?`<button type="button" class="btn ghost" data-fc-copy-md="${esc(selected.id)}">Copy CV Markdown</button>`:''}
     ${j?`<button type="button" class="btn ghost" data-fc-open-list="${esc(j._id)}">Inspect in List</button>`:''}
     ${p?`<button type="button" class="btn ghost" data-fc-open-doc="${esc(p._id)}">Open in Documents</button>`:''}
     ${j&&!selected.hasCv?`<button type="button" class="btn primary" data-fc-run-fit="${esc(j._id)}">Run AI Fit Check</button>`:''}
    </div>
   </div>
   <div class="fc-spec-grid">
    <section class="fc-spec-sec full">
     <h4>Fit Verdict & Summary</h4>
     <div class="fc-item-tags">${fitChecksDraftDecisionBadge(selected.decision,selected.status)}${locNote?`<span class="fc-badge">${esc(locNote)}</span>`:''}${selected.cvDoc?'<span class="fc-badge blue">Site-built CV (.docx)</span>':''}</div>
     <p class="fc-spec-copy">${esc(selected.summary||(selected.status==='queued'?'Queued from List via “Check fit and create CV”. Run Analyze & Create CV to populate full AI match criteria and generate a tailored .docx CV.':'Site-built CV is available for this role. Run or re-open this role in Documents for full requirement notes.'))}</p>
    </section>
    <section class="fc-spec-sec">
     <h4>Matched Strengths (${selected.matches.length})</h4>
     ${selected.matches.length?`<ul class="fc-req-list">${selected.matches.map(m=>`<li>${esc(m)}</li>`).join('')}</ul>`:'<p class="fc-spec-copy">No structured match bullets stored for this item yet.</p>'}
    </section>
    <section class="fc-spec-sec">
     <h4>Gaps & Screening Flags (${selected.gaps.length+selected.flags.length})</h4>
     ${(selected.gaps.length||selected.flags.length)?`<ul class="fc-req-list">${[...selected.gaps,...selected.flags].map(g=>`<li>${esc(g)}</li>`).join('')}</ul>`:'<p class="fc-spec-copy">No gaps or screening flags recorded.</p>'}
    </section>
    <section class="fc-spec-sec full">
     <h4>Tailored CV Specification</h4>
     ${docFacts?`<p class="fc-spec-copy">${docFacts}</p>`:''}
     ${selected.cvEdits.length?`<ul class="fc-req-list">${selected.cvEdits.map(e=>`<li>${esc(e)}</li>`).join('')}</ul>`:(!docFacts&&!excerpt?'<p class="fc-spec-copy">No tailored CV edits generated yet.</p>':'')}
     ${excerpt?`<pre class="fc-cv-preview">${esc(excerpt)}</pre>`:''}
    </section>
   </div>
  </article>`;
 }
 const filters=[
  ['all','All',counts.all],
  ['cv','CV Ready',counts.cv],
  ['analyzed','Analyzed',counts.analyzed],
  ['queued','Queued',counts.queued]
 ];
 root.innerHTML=`<header class="fc-head">
  <div class="fc-head-t">
   <div class="fc-title-row">
    <h1>Fit checks</h1>
    <span class="fc-draft-pill">Frontend Draft · Local Preview</span>
   </div>
   <p class="fc-sub">In-depth view of roles checked via “Check fit and create CV” and site-tailored CVs. Clicks in List are tracked locally until wired to a dedicated backend route.</p>
  </div>
 </header>
 <div class="fc-stats">
  <div class="fc-stat"><span class="k">Tracked Roles</span><span class="v">${counts.all}</span><span class="s">Checked or CV-backed postings</span></div>
  <div class="fc-stat"><span class="k">Tailored CVs</span><span class="v">${counts.cv}</span><span class="s">Ready .docx or markdown drafts</span></div>
  <div class="fc-stat"><span class="k">Strong Fit</span><span class="v">${strongCount}</span><span class="s">${counts.analyzed} analyzed total</span></div>
  <div class="fc-stat"><span class="k">Stretch / Gaps</span><span class="v">${gapCount}</span><span class="s">Flagged for closer review</span></div>
 </div>
 <div class="fc-filters" role="group" aria-label="Filter fit checks">
  ${filters.map(([id,label,count])=>`<button type="button" class="fc-pill${FC_DRAFT_STATE.filter===id?' on':''}" data-fc-filter="${id}">${esc(label)}<span class="c">${count}</span></button>`).join('')}
 </div>
 ${filtered.length?`<div class="fc-split"><div class="fc-list" role="listbox" aria-label="Checked postings">${listHtml}</div>${detailHtml}</div>`:detailHtml}`;
}
function fitChecksDraftInit(){
 if(!FC_DRAFT_WRAPPED_POSTINGS&&typeof gotPostings==='function'){
  FC_DRAFT_WRAPPED_POSTINGS=true;
  const origGotPostings=gotPostings;
  gotPostings=function(ps){
   const r=origGotPostings.apply(this,arguments);
   if(S.view==='fit-checks')renderFitChecksDraftView();
   return r;
  };
 }
 let section=$('#v-fit-checks');
 if(!section){
  section=document.createElement('section');
  section.id='v-fit-checks';
  section.hidden=true;
  section.setAttribute('aria-label','Fit checks');
  const anchor=$('#v-to-review')||$('#main');
  if(anchor&&anchor.parentNode)anchor.parentNode.insertBefore(section,anchor.nextSibling);
  section.addEventListener('click',e=>{
   const f=e.target.closest('[data-fc-filter]');
   if(f){FC_DRAFT_STATE.filter=f.dataset.fcFilter||'all';renderFitChecksDraftView();return}
   const s=e.target.closest('[data-fc-select]');
   if(s){FC_DRAFT_STATE.selected=s.dataset.fcSelect||'';renderFitChecksDraftView();return}
   const gl=e.target.closest('[data-fc-go-list]');
   if(gl){S.view='list';render();return}
   const ol=e.target.closest('[data-fc-open-list]');
   if(ol){const id=ol.dataset.fcOpenList;S.view='list';render();if(id&&typeof openDrawer==='function')openDrawer(id);return}
   const od=e.target.closest('[data-fc-open-doc]');
   if(od){const pid=od.dataset.fcOpenDoc,p=(POSTINGS||[]).find(x=>x._id===pid);if(p){S.view='review';render();CUR=p;if(typeof openSent==='function')openSent()}return}
   const rf=e.target.closest('[data-fc-run-fit]');
   if(rf){const jid=rf.dataset.fcRunFit,j=(D&&D.jobs||[]).find(x=>x._id===jid);if(j)reviewFromJob(j);return}
   const cp=e.target.closest('[data-fc-copy-md]');
   if(cp){
    const item=fitChecksDraftItems().find(x=>x.id===cp.dataset.fcCopyMd);
    if(item&&item.cvMarkdown&&navigator.clipboard?.writeText){
     navigator.clipboard.writeText(item.cvMarkdown).then(()=>{if(typeof toast==='function')toast('CV markdown copied.')}).catch(()=>{});
    }
   }
  });
 }
 if(!$('#fit-checks-tab')){
  const tab=document.createElement('button');
  tab.id='fit-checks-tab';
  tab.type='button';
  tab.dataset.v='fit-checks';
  tab.setAttribute('role','tab');
  tab.setAttribute('aria-selected','false');
  tab.innerHTML=fitChecksDraftStarSvg()+'<span class="l">Fit checks</span>';
  tab.onclick=()=>{S.view='fit-checks';render()};
  $('.seg').append(tab);
 }
}
