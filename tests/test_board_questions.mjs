import {test} from 'node:test';
import assert from 'node:assert/strict';
import {ProjectBoard} from '../src/holostark/ui/holostar.js';

const pending={id:'q',run:'catalog',revision:1,question_key:'format',ts:1,agent:'editor',
  state:'blocked',title:'Формат экспорта',body:'Включить заголовки?'};

class Node {
  constructor(tag) { this.tag=tag; this.dataset={}; this.nodes=[]; }
  append(...children) { this.nodes.push(...children); }
  replaceChildren(...children) { this.nodes=children; }
  showModal() { this.open=true; }
  close() { this.open=false; }
  focus() {}
}

function fixture(t,item=pending,native=true) {
  const ui={};
  const calls=[];
  globalThis.document={createElement:tag=>new Node(tag)};
  t.after(()=>delete globalThis.document);
  const board=Object.create(ProjectBoard.prototype);
  board.native=native;
  board.channels=[];
  board.host={hidden:false};
  board.data={tasks:[item],cards:[]};
  board.$=id=>ui[id]??=new Node(id);
  board.feed={start(){},async request(path,payload) {
    calls.push({path,payload});
    return {...item,state:'working',revision:2,answer:payload.answer};
  }};
  board.details(item);
  const fields=ui.fields.nodes;
  const input=fields.find(node=>node.tag==='label')?.nodes.find(child=>child.tag==='textarea');
  return {board,ui,calls,fields,input,submit:()=>ui.editor.onsubmit({preventDefault(){}})};
}

test('an assigned task shows the agent result as plain text alongside the original request',t=>{
  const task={run:'catalog',agent:'editor',title:'Review',state:'blocked',ts:3,
    body:'Check my draft',result:'Missing input\\n<img src=x onerror=alert(1)>'};
  const {fields}=fixture(t,task,false);
  assert.deepEqual(fields.filter(node=>node.tag==='p').map(node=>node.textContent),[task.body,task.result]);
  const empty=fixture(t,{...task,result:''},false);
  assert.deepEqual(empty.fields.filter(node=>node.tag==='p').map(node=>node.textContent),[task.body]);
});

test('the native question form submits just the answer and revision once, never a state or chat message',async t=>{
  const {ui,calls,fields,input,submit}=fixture(t);
  assert.equal(input.tag,'textarea');
  assert.equal(input.maxLength,1600);
  assert.ok(fields.some(node=>node.textContent===pending.body));
  assert.equal(ui.save.textContent,'Передать ответ агенту');
  input.value='  ';
  await submit();
  assert.equal(calls.length,0);
  assert.match(ui.error.textContent,/Введите ответ/);
  input.value='  Да, включить. ';
  await Promise.all([submit(),submit()]);
  assert.deepEqual(calls,[{path:'/questions/answer',payload:{id:'q',run:'catalog',revision:1,answer:'Да, включить.'}}]);
  assert.equal(ui.sheet.open,false);
});

test('stale question and mismatched receipt keep the response available and show the error',async t=>{
  const {board,ui,calls,input,submit}=fixture(t);
  input.value='Не подходит';
  board.data.tasks=[{...pending,revision:2}];
  await submit();
  assert.equal(calls.length,0);
  assert.match(ui.error.textContent,/Вопрос изменился/);
  board.data.tasks=[pending];
  board.feed.request=async()=>({...pending,answer:input.value,state:'working',revision:2,id:'other'});
  await submit();
  assert.equal(input.value,'Не подходит');
  assert.equal(input.readOnly,false);
  assert.ok(ui.sheet.open);
  assert.match(ui.error.textContent,/подтвердить ответ/);
});

for (const state of ['working','done','stopped']) {
  test('answered question stays read-only and text-only in '+state,t=>{
    const item={...pending,state,answer:'<img onerror=alert()>',body:
      'javascript:open() https://example.invalid/path'};
    const {ui,fields,input}=fixture(t,item);
    assert.ok(ui.save.hidden);
    assert.equal(input,undefined);
    assert.ok(fields.some(node=>node.textContent===item.answer));
    assert.ok(fields.some(node=>node.textContent===item.body));
    assert.equal(fields.some(node=>node.textContent==='Ответ учтён'),state==='done');
    assert.equal(fields.some(node=>node.textContent?.includes('Подтверждения обработки пока нет')),state==='working');
    assert.ok(!fields.some(node=>['button','a','select'].includes(node.tag)));
  });
}

test('inbox separates requests, answers in progress and completed questions',t=>{
  const {board}=fixture(t);
  const list=new Node('section');
  board.$=()=>list;
  list.querySelector=()=>null;
  board.inbox([pending,{...pending,state:'working',answer:'Ответ'},{...pending,state:'done'}],[pending]);
  const [requests,heading,working,closed]=list.nodes;
  assert.equal(heading.textContent,'Ждём подтверждения от агентов');
  assert.equal(requests.nodes.length,1);
  assert.equal(working.nodes.length,1);
  assert.equal(closed.tag,'details');
  assert.equal(closed.open,false);
  assert.equal(requests.nodes[0].nodes.find(node=>node.className==='preview').textContent,'Включить заголовки?');
  assert.equal(working.nodes[0].nodes.at(-1).textContent,'Ответ сохранён');
  assert.equal(working.nodes[0].nodes.some(node=>node.textContent==='Ответ'),false);
});
