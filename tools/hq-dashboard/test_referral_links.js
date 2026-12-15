// CHQ-100: manual, per-posting "Find referrals" in the Fit Checks detail. Fictional postings only.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, 'hosted/pc-tools.js'), 'utf8');
const script = source.slice(source.indexOf('const FC_DRAFT_STATE'), source.indexOf('function fitChecksDraftInit'));
const company = 'Example & Sons "Labs"';
const title = 'C++ Analyst <Cloud>';
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const PEOPLE = /linkedin\.com\/search\/results\/people/;

// One sandbox per page load: state persists between renders, like the browser.
function page(postings) {
 const root = {};
 const context = {
  $: () => root, CLS: [], esc, URL, IC: {dl: ''}, pcDate: v => v,
  D: {jobs: postings.map((p, i) => ({_id: `j${i}`, Company: p.employer, Role: p.role, judgement: {action: p.action || ''}}))},
  CVS: [{made_by: 'site', job_id: 'j0', id: 'fake-cv'}],
  POSTINGS: postings.map((p, i) => ({_id: `p${i}`, jobId: `j${i}`, timestamp: `2026-12-1${9 - i}`,
   fit: {decision: p.decision, summary: 'Fictional example', location_ok: p.locationOk}})),
 };
 vm.runInNewContext(script, context);
 const run = code => vm.runInContext(code, context);
 return {
  html: () => { run('renderFitChecksDraftView()'); return root.innerHTML; },
  select: id => run(`FC_DRAFT_STATE.selected=${JSON.stringify(id)}`),
  items: () => run('fitChecksDraftItems().map(x=>x.id)'),
  idFor: name => run(`fitChecksDraftItems().find(x=>x.company===${JSON.stringify(name)}).id`),
  // The click handler calls this helper; it changes view state only.
  reveal: id => run(`fitChecksShowReferrals(${JSON.stringify(id)})`),
 };
}
const posting = (fields = {}) => ({employer: company, role: title, decision: 'STRONG', locationOk: true, ...fields});
const peopleLinks = html => [...html.matchAll(/<a [^>]*href="([^"]+)"[^>]*>/g)].filter(([, href]) => PEOPLE.test(href));

// 1. Nothing opens or renders on load, for every fit label; the action is offered instead.
for (const decision of ['STRONG', 'STRETCH', 'SKIP', 'UNKNOWN', '']) {
 const p = page([posting({decision})]);
 const before = p.html();
 assert.doesNotMatch(before, PEOPLE, `no shortcut before the click (${decision || 'unscored'})`);
 assert.match(before, /data-fc-referrals="[^"]+"[^>]*>Find referrals</, `action offered (${decision || 'unscored'})`);
 p.reveal(p.items()[0]);
 const after = p.html();
 const links = peopleLinks(after);
 assert.equal(links.length, 2, `two shortcuts after the click (${decision || 'unscored'})`);
 for (const [tag] of links) {
  assert.match(tag, /target="_blank"/);
  assert.match(tag, /rel="noopener noreferrer"/);
 }
 const urls = links.map(([, href]) => new URL(href.replaceAll('&amp;', '&')));
 for (const url of urls) {
  assert.equal(url.origin, 'https://www.linkedin.com');
  assert.equal(url.pathname, '/search/results/people/');
  assert.deepEqual([...url.searchParams.keys()], ['keywords'], 'no profile or CV data in the URL');
 }
 assert.equal(urls[0].searchParams.get('keywords'), company);
 assert.equal(urls[1].searchParams.get('keywords'), `${company} ${title}`);
 for (const action of [/Download CV/, /Inspect in List/, /Open in Documents/]) {
  assert.match(before, action); assert.match(after, action);
 }
}

// 2. A location warning stays visible and unchanged; it does not hide the action.
{
 const p = page([posting({decision: 'STRONG', locationOk: false})]);
 const warning = html => html.match(/<span class="fc-badge">Location mismatch flagged<\/span>/g) || [];
 const before = p.html();
 assert.equal(warning(before).length, 1);
 p.reveal(p.items()[0]);
 const after = p.html();
 assert.deepEqual(warning(after), warning(before));
 assert.equal(peopleLinks(after).length, 2);
}

// 3. Shortcuts belong to the one posting the user chose.
{
 const p = page([posting({employer: 'Fable Workshop', role: 'Data Analyst'}),
                 posting({employer: 'Example Labs', role: 'Ops Analyst', decision: 'SKIP'})]);
 const first = p.idFor('Fable Workshop'), second = p.idFor('Example Labs');
 p.select(first); p.reveal(first);
 assert.match(p.html(), /keywords=Fable\+Workshop/);
 p.select(second);
 const other = p.html();
 assert.doesNotMatch(other, PEOPLE, 'another posting does not inherit revealed shortcuts');
 assert.match(other, /data-fc-referrals="[^"]+"[^>]*>Find referrals</);
}

// 4. Missing or placeholder employer or title: no action and no misleading link.
for (const fields of [{employer: ''}, {employer: 'Unknown company'}, {employer: 'N/A'}, {role: ''}, {role: 'Checked role'},
                      {role: 'Role not specified'}]) {
 const p = page([posting(fields)]);
 const before = p.html();
 assert.doesNotMatch(before, /data-fc-referrals=/, JSON.stringify(fields));
 p.reveal(p.items()[0]);
 assert.doesNotMatch(p.html(), PEOPLE, JSON.stringify(fields));
}

console.log('CHQ-100 referral link checks passed.');
