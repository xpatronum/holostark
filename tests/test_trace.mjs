import test from "node:test";
import assert from "node:assert/strict";
import {peakOverlap,projectTrace,readTrace,traceLog} from "../src/holostark/ui/trace-data.js";

const run = "project";
const root = {run,execution:"root",agent:"main",ts:1000,started_ms:0,kind:"final",state:"done",
  usage:{input_tokens:100,output_tokens:10,cached_input_tokens:88,reasoning_output_tokens:3}};
const one = {...root,execution:"one",parent:"root",agent:"search",started_ms:50,ts:700};
const two = {...one,execution:"two",agent:"index",started_ms:100,ts:750};
const page = (items,executions = [root,one,two]) => ({trace_id:"root",task_id:"task",executions,items});
const item = (id,kind,ts,execution,extra = {}) => ({id,kind,ts,span_id:"same",execution,run,...extra});
const a = item("a","tool.start",20,"root",{tool:"search"});
const b = item("b","tool.result",55,"root",{outcome:"received"});
const c = item("c","tool.start",80,"one",{tool:"index"});
const d = item("d","tool.result",85,"one",{outcome:"ok",duration_ms:3});

test("reverse pages, overlap and the same span ID on separate agents preserve exact pairs",async () => {
  const values = await readTrace(async cursor => cursor ? page([b,a]) : {...page([d,c,b]),next:"next"});
  const trace = projectTrace(values);
  assert.deepEqual(trace.calls.map(row => [row.owner.agent,row.start.tool,row.outcome,row.duration]),
    [["main","search","received",35],["search","index","ok",3]]);
  assert.equal(trace.items.length,4);
  assert.deepEqual(trace.agents.map(x => x.calls.length),[1,1,0]);
  assert.equal(trace.active,false);
  assert.deepEqual(trace.peak,{count:3,ts:100,end:700});
});

test("open, late and unmatched results never acquire invented durations or successes",() => {
  const events = [b,c,item("e","tool.start",77,"two",{tool:"last"}),item("f","tool.result",76,"two",{outcome:"error"})];
  const trace = projectTrace(page(events));
  assert.equal(trace.calls[0].start,undefined);
  assert.equal(trace.calls[0].duration,null);
  assert.equal(trace.agents[0].calls.length,0);
  assert.equal(trace.calls[1].outcome,"error");
  assert.equal(trace.calls[1].duration,null);
  assert.equal(trace.calls[2].outcome,undefined);
  assert.equal(projectTrace(page([...events,d])).calls[2].duration,3);
});

test("messages are lateral only between confirmed separate branches",() => {
  const link = (id,target,target_execution) => item(id,"agent.link",70,"one",{target,target_execution,relation:"message",span_id:id});
  const rows = [link("a","main"),link("b","index"),link("c","index","two"),link("d","unknown","root")];
  const trace = projectTrace(page(rows));
  assert.deepEqual(trace.links.map(x => x.lateral),[false,true,true,false]);
  const duplicate = {...two,execution:"other"};
  const uncertain = projectTrace(page(rows,[root,one,two,duplicate]));
  assert.deepEqual(uncertain.links.map(x => x.lateral),[false,false,true,false]);
  assert.equal(uncertain.links[1].to,undefined);
});

test("reply usage never doubles billed totals, unknown usage remains separate from an explicit zero",() => {
  const event = item("reply","model.usage",20,"root",{usage:root.usage});
  const trace = projectTrace(page([event,event],[root,{...one,usage:null},{...two,usage:{input_tokens:0,output_tokens:0}}]));
  assert.equal(trace.models.length,1);
  assert.equal(trace.agents[0].replies.length,1);
  assert.deepEqual(trace.sums,{...root.usage,measured:2,executions:3});
  assert.equal(projectTrace(page([],[{...root,usage:null}])).sums.measured,0);
});

test("timelines use open intervals, merges at a handoff, and live clock until a final event",() => {
  assert.deepEqual(peakOverlap([{started_ms:0,end:10},{started_ms:10,end:130}]),{count:1,ts:0,end:130});
  const trace = projectTrace(page([],[root,{...one,ts:60,state:"working",kind:"progress"}]),2000);
  assert.equal(trace.active,true);
  assert.equal(trace.end,2000);
  assert.deepEqual(trace.peak,{count:2,ts:50,end:1000});
  assert.equal(projectTrace(page([],[{...root,state:"blocked"}])).active,false);
});

test("complete event export carries execution identity, never the activity preview",async () => {
  const trace = projectTrace(page([b,c,a],[{...root,preview:"private"},one]));
  const raw = await traceLog(trace).text();
  assert.ok(!raw.includes("private"));
  const events = raw.trim().split("\n").map(line => JSON.parse(line));
  assert.deepEqual(events.map(x => x.id),["a","b","c"]);
  assert.equal(events.at(-1).agent,"search");
  assert.equal(events.at(-1).parent,"root");
  assert.ok(events.every(e => e.task_id === "task"));
});

test("changing tree, cursor loop or incomplete roster cannot display a partial history",async () => {
  await assert.rejects(() => readTrace(async cursor => ({...page([]),trace_id:cursor ? "other" : "root",next:"n"})));
  await assert.rejects(() => readTrace(async () => ({...page([]),next:"n"})));
  await assert.rejects(() => readTrace(async () => ({...page([a]),total:2})));
  assert.throws(() => projectTrace(page([a],[one])));
  assert.throws(() => projectTrace(page([c],[root])));
});

test("a live refresh only needs new rows, traversing older pages to recover a delayed result",async () => {
  const prior = projectTrace(page([a,c]));
  const requests = [];
  const updated = await readTrace(async (before,known) => {
    requests.push([before,known]);
    if (before) return {...page([b,a]),next:null};
    return {...page([c]),total:3,next:"older"};
  },prior);
  assert.deepEqual(requests,[[undefined,2],["older",undefined]]);
  const next = projectTrace(updated);
  assert.equal(next.calls[0].duration,35);
  assert.equal(next.items.length,3);
  const recent = await readTrace(async (before,known) => {
    assert.equal(before,undefined);
    assert.equal(known,3);
    return {...page([d]),total:4,next:"unneeded"};
  },next);
  assert.equal(projectTrace(recent).calls[1].duration,3);
  const same = await readTrace(async () => ({...page([]),total:3,next:null}),next);
  assert.deepEqual(projectTrace(same).items,next.items);
  await assert.rejects(() => readTrace(async () => ({...page([]),total:3,trace_id:"other"}),next));
});

test("short role names never hide distinct agents or turn ambiguous aliases into recipients",() => {
  const peer = {...one,agent:"lookup",execution:"sibling",role:"engineer"};
  const a = {...one,agent:"engineer_lookup",role:"engineer"};
  const b = {...two,agent:"critic_lookup",role:"critic"};
  const link = item("link","agent.link",105,"root",{target:"lookup",relation:"message"});
  const trace = projectTrace(page([link],[root,a,b,peer]));
  assert.equal(trace.links[0].to.execution,"sibling");
  assert.deepEqual(trace.agents.map(row => row.short),["main","engineer_lookup","critic_lookup","lookup"]);
});

test("messages with indirect ancestors or disconnected agents never count as peer traffic", () => {
  const branch = {...one,execution:"branch",agent:"branch",parent:"one"};
  const leaf = {...one,execution:"leaf",agent:"leaf",parent:"branch"};
  const orphan = {...one,execution:"orphan",agent:"orphan",parent:"missing"};
  const cycle = {...one,execution:"cycle",agent:"cycle",parent:"cycle"};
  const rows = [root,one,two,branch,leaf,orphan,cycle];
  const send = (from,to) => item(from.execution+"-"+to.execution,"agent.link",200,from.execution,{
    target:to.agent, target_execution:to.execution, relation:"message"
  });
  const links = [send(one,leaf),send(leaf,one),send(two,leaf),send(leaf,orphan),send(cycle,leaf)];
  for (const [index,link] of links.entries()) {
    const trace = projectTrace(page([link],rows));
    assert.equal(trace.links[0].lateral,index === 2);
  }
});
