import test from "node:test";
import assert from "node:assert/strict";
import {setLanguage} from "../src/holostark/ui/i18n.js";
import {condition, MonitorPanel} from "../src/holostark/ui/monitors.js";

class Node {
  constructor(tag) {
    this.tag=tag; this.children=[]; this.dataset={};
  }
  get firstElementChild() {return this.children.at(0)}
  get lastElementChild() {return this.children.at(-1)}
  append(...nodes) {
    for (const n of nodes) n.parent=this;
    this.children.push(...nodes);
  }
  replaceChildren(...nodes) {this.children=[]; this.append(...nodes)}
  remove() {this.parent.children=this.parent.children.filter(n=>n!==this)}
  get words() {return [this.textContent,...this.children.map(n=>n.words)].filter(Boolean).join(" ")}
}

const danger="<img src=x onerror=alert(1)>";
function row(run,levels=[]) {
  return {run,agent:"watcher",name:run,checked_ms:1,error:null,
    observation:{observed_ms:1,summary:"Report "+run,
      metrics:[{label:"Count",value:27}], findings:levels.map(level=>({level,title:danger}))}};
}
const next = () => new Promise(resolve=>setImmediate(resolve));

test("an observation error has priority over the last known reading",()=>{
  assert.equal(condition(row("a")),"ok");
  assert.equal(condition(row("a",["warning","owner"])),"owner");
  assert.equal(condition(row("a",["owner","error"])),"error");
  assert.equal(condition({...row("a",["owner"]),error:"stale"}),"stale");
});

test("data stays scoped, text-only and independent of permission to launch work", async()=>{
  globalThis.document = {createElement:tag=>new Node(tag)};
  const root = new Node("section");
  const calls = [];
  const panel = new MonitorPanel(root,{request:async (path,body)=>{
    calls.push([path,body]);
    return [row("a",["owner"]),row("b")];
  }});
  try {
    panel.select(true,"a","board");
    await next();
    assert.deepEqual(calls,[["/monitors?run=a",null]]);
    assert.equal(root.children.length,1);
    assert.match(root.words,/Нужен ответ/);
    setLanguage("en",false);
    panel.localize();
    assert.match(root.words,/Needs input/);
    assert.equal(calls.length,1);
    assert.ok(root.words.includes(danger));
    assert.ok(!root.words.includes("Report b"));
    const item = root.firstElementChild;
    item.open=true;
    panel.update([row("a")]);
    assert.equal(item.dataset.level,"ok");
    assert.match(root.words,/Healthy/);
    assert.equal(root.firstElementChild,item);
    assert.equal(item.open,true);
    panel.update([{...row("a",["error"]),error:"stale"}]);
    assert.match(root.words,/Last available data/);
    assert.ok(!root.words.includes(danger));
    assert.ok(!root.words.includes("Report a"));
    panel.update([]);
    assert.equal(root.hidden,true);
    assert.equal(root.children.length,0);
  } finally {setLanguage("ru",false); panel.select(false,"a","board")}
});

test("changing channels cancels the previous request and hiding the board stops reads", async()=>{
  globalThis.document = {createElement:tag=>new Node(tag)};
  const requests = [];
  const root = new Node("section");
  const panel = new MonitorPanel(root,{request:(path,body,signal)=>new Promise(resolve=>{
    requests.push({path,signal,resolve});
  })});
  try {
    panel.select(true,"a","board");
    panel.select(true,"b","agents");
    assert.equal(requests[0].signal.aborted,true);
    requests[1].resolve([row("b")]);
    requests[0].resolve([row("a")]);
    await next();
    assert.match(root.words,/Report b/);
    assert.doesNotMatch(root.words,/Report a/);
    panel.select(true,"b","history");
    assert.ok(root.hidden);
    assert.equal(requests.length,2);
  } finally {panel.select(false,"b","agents")}
});

test("a late response after the deadline never leaves the previous good state on screen",async()=>{
  globalThis.document = {createElement:tag=>new Node(tag)};
  const root = new Node("section");
  let finish;
  const panel = new MonitorPanel(root,{request:()=>new Promise(resolve=>{finish=resolve})});
  try {
    panel.select(true,"a","board");
    panel.update([row("a")]);
    panel.request.abort("timeout");
    finish([row("a")]);
    await next();
    assert.equal(root.firstElementChild.dataset.level,"timeout");
    assert.match(root.words,/Время ожидания истекло/);
    setLanguage("en",false);
    panel.localize();
    assert.match(root.words,/Timed out/);
    assert.doesNotMatch(root.words,/Report a/);
    assert.doesNotMatch(root.words,/Count/);
  } finally {setLanguage("ru",false); panel.select(false,"a","board")}
});
