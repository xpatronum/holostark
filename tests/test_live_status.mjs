import test from "node:test";
import assert from "node:assert/strict";
import {cards, jobsFor, notice, noticeState, openJob, orderOf, quietFor, quotaInfo, remaining, reorder,
  roadmapInfo, suggestions} from "../src/holostark/ui/live-model.js";
import {ExecutionView} from "../src/holostark/ui/executions.js";
import {LiveStatus} from "../src/holostark/ui/live-status.js";

const job = {agent:"Codex",run:"main",execution:"one",started_ms:1000,kind:"status",state:"working",ts:1100};
const done = {...job,kind:"final",state:"done",ts:1250};
const question = {run:"main",id:"id",question_key:"new",state:"blocked"};
const service = {run:"main",agent:"RSS",state:"working"};

test("service availability and old jobs are not current work",()=>{
  const terminal = {...done,state:"blocked"};
  assert.equal(openJob(terminal),false);
  assert.equal(openJob(service),false);
  const model = jobsFor([service,terminal], [question,{...question,id:"b",state:"working",answer:"yes"},
    {id:"old",state:"stopped"},{id:"archive",state:"done"}]);
  assert.equal(model.active.length,0);
  assert.equal(model.services.length,1);
  assert.equal(model.pending.length,1);
  assert.equal(model.awaiting.length,1);
  assert.equal(model.queue.length,0);
  assert.deepEqual(model.history,[terminal]);
});

test("parallel work, descendants and linked tasks stay in their own channels",()=>{
  const child = {...job,parent:"one",execution:"two",state:"blocked"};
  const model = jobsFor([child,{...job,task_id:"x"},{...job,run:"other",state:"queued"}],
    [{id:"x",run:"main",state:"working"},{id:"x",run:"other",state:"queued"}]);
  assert.deepEqual(model.active.map(row => row.depth),[0,1,0]);
  assert.equal(model.working,1);
  assert.equal(model.blocked,1);
  assert.equal(model.queued,1);
  assert.deepEqual(model.queue,[{id:"x",run:"other",state:"queued"}]);
});

test("percentage extrapolation uses when the agent reported it, not sample count",()=>{
  assert.equal(remaining({...job,seq:82,step_seq:11},2000),null);
  const base = {...job,typical_ms:5000};
  assert.deepEqual(remaining({...base,progress:{percent:15,ts:1500}},3000),{ms:3000,source:"history"});
  const progress = {...base,progress:{percent:50,ts:3000}};
  assert.deepEqual(remaining(progress,4000),{ms:1000,source:"agent"});
  assert.equal(remaining(progress,5001),null);
  assert.equal(remaining({...base,state:"blocked"},3000),null);
  assert.equal(remaining({...base,kind:"final"},3000),null);
});

test("a quiet run shows time since its latest event without guessing a terminal state",()=>{
  assert.equal(quietFor(job,job.ts + 89999),0);
  assert.equal(quietFor(job,job.ts + 90000),90000);
  assert.equal(quietFor({...job,state:"blocked"},job.ts + 100000),0);
  assert.equal(quietFor(done,done.ts + 120000),0);
  assert.equal(openJob(job),true);
});

test("windows never forecast from stale, reset or very early observations",()=>{
  const at = 19000000;
  const quota = (used_percent,left,patch={}) => quotaInfo({observed_ms:at,windows:[
    {minutes:300,resets_ms:at+left*60000,used_percent}],...patch},at);
  assert.equal(quota(25,150).lasts,true);
  assert.equal(quota(75,150).first.full,50*60000);
  assert.equal(quota(50,280).first,undefined);
  assert.equal(quota(99.9,100).windows[0].percent,99);
  assert.equal(quota(100,50).first.full,0);
  assert.equal(quota(99,-1).windows[0].expired,true);
  assert.equal(quota(90,200,{observed_ms:at-900000}).first,undefined);
  assert.equal(quota(25,150,{stale:true}).lasts,false);
  assert.equal(quotaInfo(null,at).lasts,false);
});

test("a forecast is anchored to the last reading and cannot move forward without new data",()=>{
  const at = 19000000;
  const window = {minutes:300,resets_ms:at+270*60000,used_percent:20};
  const sample = {observed_ms:at,windows:[window]};
  assert.equal(quotaInfo(sample,at).first.full,120*60000);
  assert.equal(quotaInfo(sample,at+10*60000).first.full,110*60000);
  assert.equal(quotaInfo({...sample,windows:[{...window,used_percent:99}]},at+10*60000).first,undefined);
});

test("roadmap excludes review hours and scales running hours by remaining steps",()=>{
  const phases = [{state:"done",hours:[1,3]},{state:"review",hours:[2,4]},
    {state:"running",hours:[4,8],steps:[{done:true},{done:false}]},{state:"open",hours:[1,3]}];
  assert.deepEqual(roadmapInfo({phases}),{complete:1,percent:38,hours:[3,7],partial:false});
  assert.equal(roadmapInfo({phases:[...phases,{state:"open"}]}).partial,true);
  assert.equal(roadmapInfo({phases:[{state:"running",steps:[{done:true}]}]}).percent,99);
  assert.equal(roadmapInfo({phases:[{state:"done"}]}).percent,100);
});

test("suggestions are scoped and the preference key contains no text",()=>{
  const value = {...done,suggestions:["Read <b>next</b>"]};
  const agents = [value,{...value,run:"another"},{...job,suggestions:["No"]}];
  const groups = suggestions(agents,[]);
  assert.equal(groups.size,2);
  const [{key,text}] = groups.get("main");
  assert.doesNotMatch(key,/Read|next/);
  assert.equal(text,value.suggestions[0]);
  assert.deepEqual([...suggestions(agents,[key]).keys()],["another"]);
});

test("arrows swap visible neighbors only and stored order tolerates updates",()=>{
  assert.deepEqual(orderOf(["agents","agents","photo","nope"]),["agents","limits","ask","ideas","roadmap"]);
  assert.deepEqual(orderOf({broken:true}),cards);
  assert.deepEqual(reorder(cards,["limits","agents"],"agents",-1),["agents","ask","limits","ideas","roadmap"]);
  assert.equal(reorder(cards,["limits"],"limits",1),cards);
});

test("a bell observes transitions, never reloads, counter-only changes, or a scoped-out job",()=>{
  const snapshot = (rows,tasks=[]) => noticeState(jobsFor(rows,tasks));
  const baseline = snapshot([job]);
  assert.equal(notice(null,snapshot([done],[question])),null);
  assert.equal(notice(baseline,snapshot([{...job,seq:100}])),null);
  assert.equal(notice(baseline,snapshot([])),null);
  assert.equal(notice(baseline,snapshot([{...done,run:"other"}])),null);
  assert.equal(notice(baseline,snapshot([done])),"finish");
  assert.equal(notice(baseline,snapshot([{...job,state:"blocked"}])),"question");
  const needsReply = snapshot([done],[question]);
  assert.equal(notice(baseline,needsReply),"question");
  assert.equal(notice(needsReply,needsReply),null);
});

test("a displaced final rings once and keeps details and suggestions in the selected channel",()=>{
  const sounds = [];
  const parallel = {...job,execution:"two"};
  const final = {...done,seq:1,suggestions:["next"]};
  const foreign = {...final,run:"other",suggestions:["unrelated"]};
  const board = {run:"main",agents:[job,parallel],data:{tasks:[]}};
  const panel = Object.assign(Object.create(LiveStatus.prototype),{
    board,online:true,draw(){},clocks:[],play:event => sounds.push(event)
  });
  panel.sample();
  board.agents = [{...parallel,kind:"progress",ts:1300}];
  board.data.live_recent = [foreign,final,final,{...parallel,execution:"stale"}];
  panel.sample();
  panel.sample();
  assert.deepEqual(sounds,["finish"]);
  assert.deepEqual(panel.model.history,[final]);
  assert.equal(panel.jobs.get("main/one"),final);
  assert.equal(panel.jobs.size,2);
  assert.deepEqual(suggestions(panel.model.history,[]).get("main").map(x => x.text),["next"]);
  assert.equal(board.agents.length,1);
  const overview = jobsFor([...board.agents,final],[],board.data.live_recent);
  assert.equal(overview.history.length,2);
  assert.equal(overview.indexed.get("other/one"),foreign);
  assert.equal(notice(null,noticeState(overview)),null);

  const active = {item:{...job,seq:0}};
  const details = Object.assign(Object.create(ExecutionView.prototype),{
    board,active,relations(){},update(view,item){view.item = item;}
  });
  details.refresh(board.agents);
  assert.equal(active.item,final);
});

test("the first feed result after reconnect sets a fresh baseline",()=>{
  const sounds = [];
  const board = {run:"main",agents:[done],data:{tasks:[question]}};
  const panel = Object.assign(Object.create(LiveStatus.prototype),{
    running:true,board,online:false,draw(){},clocks:[],play:event => sounds.push(event),
    previous:noticeState(jobsFor([job],[]))
  });
  panel.sample();
  panel.connected(true);
  panel.sample();
  assert.deepEqual(sounds,[]);
  board.data.tasks.push({...question,id:"another"});
  panel.sample();
  assert.deepEqual(sounds,["question"]);
});

test("a late roadmap response from a closed channel cannot replace current results",async()=>{
  let release;
  const delayed = new Promise(resolve => { release = resolve; });
  const loaded = [];
  const panel = Object.assign(Object.create(LiveStatus.prototype),{
    board:{project:{id:"a"},feed:{request:url => {
      loaded.push(url);
      return url.endsWith("=a") ? delayed : {project:"b",roadmap:null};
    }}},
    draw(){},running:true,list:{replaceChildren(){}}
  });
  const first = panel.refresh();
  await panel.refresh();
  assert.equal(loaded.length,1);
  panel.stop();
  panel.board.project.id = "b";
  await panel.refresh();
  release({project:"a",roadmap:{goal:"unexpected"}});
  await first;
  assert.equal(panel.extra.project,"b");
  assert.deepEqual(loaded,["/live-status?project=a","/live-status?project=b"]);
});

test("suggestions append to a same-channel draft and cannot submit the form",()=>{
  const drafts = new Map([["a","Already here"],["b","Private"]]);
  const transitions = [];
  const panel = Object.assign(Object.create(LiveStatus.prototype),{
    board:{drafts,channels:[{run:"a"},{run:"b"}],navigate:(...args)=>transitions.push(args)},
    $:()=>({maxLength:4000})
  });
  panel.draft("removed","Discard");
  panel.draft("a","One\nTwo");
  assert.equal(drafts.get("b"),"Private");
  assert.equal(drafts.get("a"),"Already here\n\nOne\nTwo");
  assert.deepEqual(transitions,[["messages","a"]]);
});
