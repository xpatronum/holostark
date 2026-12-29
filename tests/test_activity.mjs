import test from "node:test";
import assert from "node:assert/strict";
import {forest, projectGroups, roster, sameRoster, tokens, totals} from "../src/holostark/ui/activity.js";
import {exportLog} from "../src/holostark/ui/executions.js";

const service = {run:"search",agent:"collector",callsign:"Collector",state:"working",role:"Сбор"};
const parent = {run:"search",agent:"collector",execution:"main",state:"done"};
const child = {...parent,agent:"rank",parent:"main",execution:"r1",state:"working"};
const unrelated = {...parent,run:"catalog",agent:"editor"};
const sum = {run:"search",agent:"rank",input_tokens:100,output_tokens:20,
  cached_input_tokens:80,reasoning_output_tokens:5,executions:1,measured:1};

test("JSONL includes meter samples and Unicode replies in order up to the selected revision",async ()=>{
  const data = [
    {seq:0, state:"working"},
    {seq:1, usage:{input_tokens:12,output_tokens:7}},
    {seq:2, text:"Проверяю\nисточники"},
    {seq:3, text:"New arrival"}
  ];
  const file = await exportLog(async cursor => cursor ?
    {items:[data[1],data[0]],next:null} : {items:[data[3],data[2]],next:"cursor"},2);
  const rows = (await file.text()).trim().split("\n").map(line => JSON.parse(line));
  assert.deepEqual(rows,data.slice(0,3));
});

test("roster keeps parallel executions and omits the duplicate service card within its own channel",()=>{
  const data = {cards:[service,{...service,run:"another"}],
    activity:[parent,{...parent,execution:"second"},child]};
  const rows = roster(data);
  assert.equal(rows.length,4);
  assert.equal(rows[0].callsign,"Collector");
  assert.equal(rows[0].role,"Сбор");
  assert.equal(rows[0].state,"done");
  assert.equal(rows.at(-1).run,"another");
  assert.equal(rows[2].callsign,"rank");
  assert.equal(roster({cards:data.cards}),data.cards);
});

test("counter updates preserve the row order while new executions and visible changes invalidate it",()=>{
  const data = {projects:[{id:"s",chats:[{run:"search"}]}],tasks:[]};
  const rows = [parent,child];
  const previous = new Map(rows.map(item => [item.run + ":" + item.execution,item]));
  const reordered = [{...child,seq:7,ts:1234,usage:sum},parent];
  assert.ok(sameRoster(previous,reordered));
  for (const change of [{state:"done"}, {preview:"Next step"}, {execution:"new"}, {role:"Other"}]) {
    assert.ok(!sameRoster(previous,[{...child,...change},parent]));
  }
  assert.ok(!sameRoster(previous,[child]));
  const ordered = agents => projectGroups(data,agents,"",new Set())[0].channels[0].agents.map(a => a.agent);
  assert.deepEqual(ordered(rows),ordered(reordered));
});

test("ancestry survives child-first arrival, active filtering and colliding ids across channels",()=>{
  const leaf = {...child,agent:"export",parent:"r1",execution:"r2",state:"done"};
  const orphan = {...child,agent:"report",parent:"somewhere",execution:"r3",state:"done"};
  const rows = [unrelated,leaf,child,parent,orphan];
  const compact = entries => entries.map(({item,depth,count})=>[item.agent,depth,count]);
  assert.deepEqual(compact(forest(rows)),[
    ["editor",0,0],["collector",0,1],["rank",1,1],["export",2,0],["report",0,0]
  ]);
  assert.deepEqual(compact(forest(rows,true)),[["collector",0,1],["rank",1,0]]);
  assert.equal(forest([{...child,parent:"r1"}]).length,1);
});

test("token totals do not count subsets twice and distinguish zero from missing data",()=>{
  const second = {...sum,agent:"model",executions:3,measured:2};
  const result = totals([sum,second]);
  assert.equal(result.executions,4);
  assert.equal(result.measured,3);
  assert.equal(tokens(result),"240");
  assert.equal(result.cached_input_tokens,160);
  assert.equal(tokens(),"—");
  assert.equal(tokens(totals([])),"—");
  assert.equal(tokens({input_tokens:0,output_tokens:0}),"0");
  assert.equal(totals([sum,{...sum,cached_input_tokens:undefined}]).cached_input_tokens,undefined);
  const rss = {executions:1,measured:1,input_tokens:0,output_tokens:0};
  assert.equal(totals([sum,rss]).cached_input_tokens,80);
  assert.equal(totals([rss,sum]).reasoning_output_tokens,5);
  const outputOnly = totals([sum,{...rss,output_tokens:1}]);
  assert.equal(outputOnly.cached_input_tokens,80);
  assert.equal(outputOnly.reasoning_output_tokens,undefined);
});

test("multi-channel projects include their own activity only and pending questions come first",()=>{
  const data = {projects:[
    {title:"Search",id:"s",chats:[{run:"search"},{run:"review"}]},
    {title:"Catalog",id:"j",chats:[{run:"catalog"}]}
  ],tasks:[{run:"catalog",question_key:"format",state:"blocked"},{run:"search",state:"blocked"}],
  usage:[sum,{...sum,run:"review"}]};
  const rows = [parent,child,unrelated];
  const [catalog,search] = projectGroups(data,rows,"",new Set(["s"]));
  assert.equal(catalog.project.id,"j");
  assert.equal(catalog.pending,1);
  assert.equal(search.pending,0);
  assert.equal(search.channels.length,2);
  assert.equal(tokens(totals(search.usage)),"240");
  const [filtered] = projectGroups(data,rows,"review",new Set());
  assert.equal(filtered.channels[0].agents.length,0);
  assert.equal(filtered.channels.length,1);
  assert.equal(tokens(totals(filtered.usage)),"120");
});

test("saved answers stay visible until acknowledged without exposing their text",()=>{
  const data = {projects:[{id:"s",chats:[{run:"search"}]}],tasks:[
    {run:"search",question_key:"reply",state:"working",answer:"Private"},
    {run:"search",question_key:"done",state:"done",answer:"Private"},
    {run:"search",state:"working"}
  ]};
  const [group] = projectGroups(data,[],"",new Set());
  assert.equal(group.pending,0);
  assert.equal(group.channels[0].awaiting,1);
  assert.equal(group.active,true);
  assert.ok(!JSON.stringify(group).includes("Private"));
});

test("the project overview skips empty channels but keeps tasks, questions and direct navigation", () => {
  const chats = ["empty","search","waiting","review","usage"].map(run => ({run}));
  const data = {projects:[{id:"p",title:"Example",chats}],
    tasks:[{run:"waiting",question_key:"q",state:"working",answer:"OK"},{run:"review",state:"queued"}],
    usage:[{...sum,run:"usage"}]};
  const channels = selected => projectGroups(data,[parent],selected,new Set())[0].channels;
  assert.deepEqual(channels("").map(c => c.run),["search","waiting","review","usage"]);
  assert.deepEqual(channels("empty").map(c => c.run),["empty"]);
  assert.equal(channels("waiting")[0].awaiting,1);
  assert.equal(channels("review")[0].openTasks,1);
  const empty = projectGroups({...data,tasks:[],usage:[]},[],"",new Set());
  assert.equal(empty[0].channels.length,chats.length);
});
