import test from "node:test";
import assert from "node:assert/strict";
import {setLanguage} from "../src/holostark/ui/i18n.js";
import {LiveStatus} from "../src/holostark/ui/live-status.js";
import {jobsFor} from "../src/holostark/ui/live-model.js";
import {agentsCard, askCard, ideasCard} from "../src/holostark/ui/live-cards.js";
import {openQuestion} from "../src/holostark/ui/board-tasks.js";

class Node {
  children = [];
  dataset = {};
  classList = {toggle() {}};
  style = {setProperty() {}};
  setAttribute() {}
  append(...nodes) { this.children.push(...nodes); }
  focus() {}
}

const channels = ["prod","test"].map(title => ({title,run:title + "-id",project:{title:"App"}}));
const questions = channels.map(({run}) => ({
  run,id:"q-" + run,revision:1,agent:"deploy",question_key:"confirm",state:"blocked",title:"Deploy?",body:"Proceed?"
}));

function fixture(t,available=channels) {
  globalThis.document = {createElement:() => new Node(),createElementNS:() => new Node()};
  t.after(() => delete globalThis.document);
  const fields = new Node(), input = new Node(), sent = [];
  const board = {
    native:true,channels:available,run:"",data:{tasks:[...questions]},
    question(item) { openQuestion(this,item); },
    modal(title,save) { this.save = save; return fields; },
    field() { return input; },
    feed:{async request(path,payload) {
      sent.push({path,payload});
      return {...payload,state:"working",revision:payload.revision+1};
    }}
  };
  function prompt() {
    const card = new Node();
    askCard({board,model:{pending:board.data.tasks,awaiting:[]}},card);
    return card.children[0].children;
  }
  return {board,fields,input,sent,prompt};
}

test("a newer identical question in another channel does not redirect an open reply",async t=>{
  const {board,fields,input,sent,prompt} = fixture(t);
  const [copy,reply] = prompt();
  assert.ok(copy.children.some(node => node.textContent === "App / prod"));
  reply.onclick();
  board.data.tasks.reverse();
  const [next] = prompt();
  assert.ok(next.children.some(node => node.textContent === "App / test"));
  assert.ok(fields.children.some(node => node.textContent === "App / prod"));
  input.value = "Yes";
  await board.save();
  assert.deepEqual(sent,[{path:"/questions/answer",payload:{id:"q-prod-id",run:"prod-id",revision:1,answer:"Yes"}}]);
});

test("unknown or duplicate destinations show the channel ID in the prompt and dialog",t=>{
  const {board,fields,prompt} = fixture(t,[]);
  for (const [available,expected] of [
    [[],"prod-id"],
    [[channels[0],{...channels[0],run:"other-id"}],"App / prod · prod-id"]
  ]) {
    board.channels = available;
    const [copy,reply] = prompt();
    assert.ok(copy.children.some(node => node.textContent === expected));
    reply.onclick();
    assert.ok(fields.children.some(node => node.textContent === expected));
  }
});

test("identical suggestions show the destination of each draft and never submit it",t=>{
  const {board,sent} = fixture(t);
  const routes = [], card = new Node();
  board.drafts = new Map();
  board.navigate = (...args) => routes.push(args);
  const history = channels.map(({run}) => ({run,agent:"deploy",execution:"one",kind:"final",suggestions:["Restart"]}));
  const live = Object.assign(Object.create(LiveStatus.prototype),{
    board,model:{history},selected:new Set(),prefs:{discarded:[]},$:() => ({maxLength:4000})
  });
  ideasCard(live,card);
  const groups = card.children.filter(node => node.className === "ls-ideas");
  assert.equal(groups.length,2);
  for (const [i,{run,title}] of channels.entries()) {
    const [label,actions] = groups[i].children;
    const [box,text] = label.children;
    assert.equal(text.children[0].textContent,"deploy · App / " + title);
    box.checked = true;
    box.onchange();
    actions.children[0].onclick();
    assert.deepEqual(routes.at(-1),["messages",run]);
    assert.deepEqual([...board.drafts],[[run,"Restart"]]);
    board.drafts.clear();
  }
  assert.deepEqual(sent,[]);
});

test("English job cards translate the default role in the fallback and tooltips only",t=>{
  const {board} = fixture(t);
  setLanguage("en",false);
  t.after(() => setLanguage("ru",false));
  for (const [role,expected] of [["Агент","Agent"],["Оператор","Оператор"]]) {
    const card = new Node();
    const job = {agent:"deploy",run:"prod-id",execution:"one",kind:"final",state:"done",ts:1000,started_ms:0,role};
    const model = jobsFor([job],[]);
    agentsCard({board,model,jobs:model.indexed,prefs:{},expanded:new Set()},card);
    const timeline = card.children.find(node => node.className === "ls-timeline");
    const row = timeline.children.find(node => node.className === "ls-job");
    const usage = row.children[1].children.find(node => node.className === "ls-line ls-meta").children[1];
    assert.equal(usage.textContent,expected);
    assert.equal(usage.title,expected);
    assert.ok(row.title.includes(" · " + expected + " · "));
  }
});
