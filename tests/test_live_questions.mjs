import test from "node:test";
import assert from "node:assert/strict";
import {askCard} from "../src/holostark/ui/live-cards.js";
import {openQuestion} from "../src/holostark/ui/board-tasks.js";

class Node {
  children = [];
  dataset = {};
  append(...nodes) { this.children.push(...nodes); }
  focus() {}
}

const channels = ["prod","test"].map(title => ({title,run:title + "-id",project:{title:"App"}}));
const questions = channels.map(({run}) => ({
  run,id:"q-" + run,revision:1,agent:"deploy",question_key:"confirm",state:"blocked",title:"Deploy?",body:"Proceed?"
}));

function fixture(t,available=channels) {
  globalThis.document = {createElement:() => new Node()};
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
