const WeeklyTarget=(()=>{
 const months=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];

 function date(value){
  if(typeof value!=='string'||!/^\d{4}-\d{2}-\d{2}$/.test(value))return null;
  const [year,month,day]=value.split('-').map(Number);
  const result=new Date(Date.UTC(2000,0,1));
  result.setUTCFullYear(year,month-1,day);
  return result.toISOString().slice(0,10)===value?result:null;
 }

 function week(today){
  const monday=date(today);
  if(!monday)return null;
  monday.setUTCDate(monday.getUTCDate()-(monday.getUTCDay()+6)%7);
  const start=monday.toISOString().split('T')[0];
  monday.setUTCDate(monday.getUTCDate()+6);
  return {start,end:monday.toISOString().split('T')[0]};
 }

 function count(jobs,today,stages){
  const range=week(today);
  if(!range)return 0;
  return jobs.filter(job=>{
   if(!stages.includes(job['My status']))return false;
   const applied=job['Date applied'];
   const day=typeof applied==='string'?applied.slice(0,10):'';
   return day>=range.start&&day<=range.end&&date(day)!==null;
  }).length;
 }

 function target(value){
  return Number.isInteger(value)&&value>=1&&value<=50?value:5;
 }

 function render({jobs,today,target:value,stages}){
  const range=week(today);
  if(!range)return '';
  const applied=count(jobs,today,stages),goal=target(value),met=applied>=goal;
  const [,month,day]=range.start.split('-').map(Number);
  const note=met?'Target met':`${goal-applied} to go`;
  return `<section id="weekly-target" class="weekly-target" data-weekly-met="${met}" aria-label="Weekly applications target"><span class="wt-lbl">Applied this week</span><b class="wt-val">${applied} / ${goal}</b><small class="wt-note">${note} · Week of ${day} ${months[month-1]}</small></section>`;
 }

 return {week,count,target,render};
})();

function weeklyTargetTile(){
 const rejected=STAGES.find(stage=>stage.id==='rejected');
 const stages=[...POST_APPLIED,...(rejected?[rejected.name]:[])];
 return WeeklyTarget.render({jobs:D.jobs,today:D.today,target:D.weekly_target,stages});
}
