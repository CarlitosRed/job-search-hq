/* CHQ-53 revise box and CHQ-54 interview stories on the review card. Fictional records only.

   Run: node tools/hq-dashboard/test_doc_features.js */
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const DF=vm.runInNewContext(fs.readFileSync(path.join(__dirname,'hosted/doc-features.js'),'utf8')+'\nDocFeatures;',
 {esc,evidenceNames:ids=>(Array.isArray(ids)?ids:[ids]).map(id=>({'E-101':'Example workflow'}[id]||'Evidence entry')).join(', ')});

const cvRecord={_id:'p1',jobId:'Jobs|7',fit:{cv_markdown:'# Alex',cv_revisions:[{feedback:'Shorter summary',at:'2026-12-09T10:00:00Z'},{feedback:'Put <SQL> first',at:'2026-12-09T11:00:00Z'}]}};

// Revise box: one per document, ids by document, feedback escaped, history shown.
const box=DF.reviseBox('cv',cvRecord,{});
assert.match(box,/<textarea[^>]*id="rv-fix-cv"[^>]*maxlength="1000"/);
assert.match(box,/<label[^>]*for="rv-fix-cv"[^>]*>What should change\?<\/label>/);
assert.match(box,/data-rv-revise="cv"/);
assert.match(box,/Revised 2 times/);
assert.match(box,/Put &lt;SQL&gt; first/);
assert.doesNotMatch(box,/<SQL>/);
assert.match(DF.reviseBox('letter',{_id:'p1',fit:{cover_letter_markdown:'Dear'}},{}),/id="rv-fix-letter"/);
assert.doesNotMatch(DF.reviseBox('letter',{_id:'p1',fit:{cover_letter_markdown:'Dear'}},{}),/Revised/);
assert.match(DF.reviseBox('cv',cvRecord,{off:true}),/data-rv-revise="cv" disabled/);
assert.equal(DF.reviseBox('cv',{_id:'p1',fit:{}},{}),'');
// Typed feedback survives a redraw: the caller passes it back in, escaped.
assert.match(DF.reviseBox('cv',cvRecord,{draft:'Shorter <b>'}),/<textarea[^>]*>Shorter &lt;b&gt;<\/textarea>/);
assert.match(DF.reviseBox('cv',cvRecord,{}),/<textarea[^>]*><\/textarea>/);
// HTML drops one newline right after <textarea>: a draft that starts with a blank line keeps it.
assert.match(DF.reviseBox('cv',cvRecord,{draft:'\nSecond line'}),/<textarea[^>]*>\n\nSecond line<\/textarea>/);
assert.equal(DF.reviseBox('report',cvRecord,{}),'');

// Stories: the button only for a linked applied job, stories listed with STAR parts and evidence names, not codes.
const story={title:'Cut a <weekly> match',requirement:'Process automation',situation:'S text',task:'T text',action:'A text',result:'R text',evidence:['E-101']};
const applied=new Set(['Jobs|7']);
const sec=DF.storiesSection({_id:'p1',jobId:'Jobs|7',fit:{stories:[story]}},{applied});
assert.match(sec,/<section class="sec" data-sec="stories"/);
assert.match(sec,/Interview stories/);
assert.match(sec,/data-rv-stories/);
assert.match(sec,/Rebuild interview stories/);
assert.match(sec,/Cut a &lt;weekly&gt; match/);
for(const part of ['Situation','Task','Action','Result'])assert.match(sec,new RegExp(part));
assert.match(sec,/Example workflow/);
assert.doesNotMatch(sec,/E-101/);
const fresh=DF.storiesSection({_id:'p1',jobId:'Jobs|7',fit:{}},{applied});
assert.match(fresh,/Build interview stories/);
assert.equal(DF.storiesSection({_id:'p1',jobId:'Jobs|8',fit:{}},{applied}),'');
assert.equal(DF.storiesSection({_id:'p1',fit:{}},{applied}),'');
// Stories already built stay visible after the job moves on (for example Rejected), without the button.
const kept=DF.storiesSection({_id:'p1',jobId:'Jobs|8',fit:{stories:[story]}},{applied});
assert.match(kept,/Cut a &lt;weekly&gt; match/);
assert.doesNotMatch(kept,/data-rv-stories/);

// Applied jobs from the page's job list and the post-applied stages.
assert.deepEqual([...DF.appliedIds([{_id:'Jobs|1','My status':'Applied'},{_id:'Jobs|2','My status':'Apply'},{_id:'Jobs|3','My status':'Offer'}],['Applied','Interview','Offer'])],['Jobs|1','Jobs|3']);

// The page includes the component once and keeps the shared files untouched by its markup.
const porter=fs.readFileSync(path.join(__dirname,'port_tracker.py'),'utf8');
assert.ok(porter.includes("read('doc-features.js')"));
console.log('doc features: all checks passed');
