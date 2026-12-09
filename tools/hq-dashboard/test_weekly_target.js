/* CHQ-47: weekly applications target. Fictional jobs only.

   Run: node tools/hq-dashboard/test_weekly_target.js */
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const WT=vm.runInNewContext(fs.readFileSync(path.join(__dirname,'hosted/weekly-target.js'),'utf8')+'\nWeeklyTarget;');
const STAGES=['Applied','Interview','Offer','Rejected'];
const job=(status,date)=>({'My status':status,'Date applied':date});
const jobs=[
 job('Applied','2026-12-07'),           // Monday: counts
 job('Interview','2026-12-13'),         // Sunday: counts
 job('Rejected','2026-12-08'),          // applied, then rejected the same week: counts once
 job('Applied','2026-12-09T00:00:00'),  // date with a time part: counts
 job('Offer','2026-12-06'),             // the Sunday before: no
 job('Applied',''),                     // no date applied: never guessed
 job('Applied',null),
 job('Apply','2026-12-08'),             // not applied yet: no
 job('Skipped','2026-12-09'),
 job('Applied','2026-12-14'),           // next Monday: no
];

// Monday to Sunday week around today.
assert.deepEqual({...WT.week('2026-12-09')},{start:'2026-12-07',end:'2026-12-13'});
assert.deepEqual({...WT.week('2026-12-07')},{start:'2026-12-07',end:'2026-12-13'});
assert.deepEqual({...WT.week('2026-12-13')},{start:'2026-12-07',end:'2026-12-13'});
assert.deepEqual({...WT.week('2026-12-14')},{start:'2026-12-14',end:'2026-12-20'});
assert.deepEqual({...WT.week('2027-01-01')},{start:'2026-12-28',end:'2027-01-03'});

assert.equal(WT.count(jobs,'2026-12-09',STAGES),4);
assert.equal(WT.count(jobs,'2026-12-13',STAGES),4);
assert.equal(WT.count(jobs,'2026-12-14',STAGES),1);
assert.equal(WT.count(jobs,'2026-12-06',STAGES),1);
assert.equal(WT.count([],'2026-12-09',STAGES),0);
assert.equal(WT.count(jobs,'',STAGES),0,'no today means no count, not a guess');

// The default target is 5; a bad target falls back to 5.
assert.equal(WT.target(undefined),5);
assert.equal(WT.target(null),5);
assert.equal(WT.target(0),5);
assert.equal(WT.target('7'),5);
assert.equal(WT.target(7),7);

const tile=(o)=>WT.render(Object.assign({jobs,today:'2026-12-09',stages:STAGES},o));
let html=tile({target:5});
assert.match(html,/Applied this week/);
assert.match(html,/4 \/ 5/);
assert.match(html,/1 to go/);
assert.doesNotMatch(html,/Target met/);
assert.match(html,/data-weekly-met="false"/);
html=tile({target:4});
assert.match(html,/4 \/ 4/);
assert.match(html,/Target met/);
assert.match(html,/data-weekly-met="true"/);
html=tile({target:undefined});
assert.match(html,/4 \/ 5/);
html=WT.render({jobs:[],today:'2026-12-09',stages:STAGES});
assert.match(html,/0 \/ 5/);
assert.match(html,/5 to go/);
assert.match(html,/Week of 7 Dec/);
assert.equal(WT.render({jobs,today:'',stages:STAGES}),'','no today, no tile');

console.log('weekly target ok');
