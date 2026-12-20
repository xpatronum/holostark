import {test} from 'node:test';
import assert from 'node:assert/strict';
import {Backlog,Workspace} from '../src/holostark/ui/workspace.js';

class Node {
  constructor(){this.value='';this.dataset={};this.children=[]}
  setAttribute(k,v){this[k]=v}
  append(...children){this.children.push(...children)}
  replaceChildren(...children){this.children=children;this.value=children[0]?.value||''}
}
const data={
  projects:[{id:'one',title:'One',chats:[{run:'a',title:'First'}]},
            {id:'two',title:'Two',chats:[{run:'b',title:'Second'}]}],
  tasks:[{run:'a',state:'done',title:'Complete',ts:500},
         {run:'b',state:'blocked',title:'<img src=x onerror=alert(1)>',ts:400}],
  cards:[{run:'a',state:'working',title:'Check data',ts:400,callsign:'Mia'}]
};
test('opening a backlog draft is read-only, reviewed text is submitted once', async t=>{
  const nodes=new Map();
  const get=id=>{
    if(!nodes.has(id))nodes.set(id,new Node());
    return nodes.get(id);
  };
  get('backlog').showModal=()=>{get('backlog').open=true};
  const writes=[];
  globalThis.Option=class{constructor(title,value){this.title=title;this.value=value}};
  t.mock.method(globalThis,'fetch',async (url,options)=>{
    assert.equal(options.headers['x-voice-token'],'example');
    if(url==='/api/board')return {ok:true,json:async()=>data};
    assert.equal(url,'/api/board/backlog');
    assert.equal(options.method,'POST');
    writes.push(JSON.parse(options.body));
    return {status:204};
  });
  const backlog=new Backlog(get,'example',{visible:false});
  backlog.remember('Исходный запрос');
  await backlog.open();
  assert.equal(get('draftText').value,'Исходный запрос');
  assert.equal(get('destination').children[2].title,'Two / Second');
  await backlog.submit();
  assert.equal(writes.length,0);
  get('destination').value='b';
  get('draftText').value='Проверить текст';
  await Promise.all([backlog.submit(),backlog.submit()]);
  assert.deepEqual(writes,[{run:'b',text:'Проверить текст'}]);
  assert.equal(get('draftSubmit').disabled,true);
  assert.equal(get('defer').hidden,true);
});

test('workspace filters live data, renders literal titles and stops updates when hidden',async t=>{
  const nodes=new Map(),get=id=>{
    if(!nodes.has(id))nodes.set(id,new Node());
    return nodes.get(id);
  };
  let visibility,online=false,calls=0,refresh;
  t.mock.method(globalThis,'setTimeout',fn=>{refresh=fn;return 1});
  Object.assign(globalThis,{
    Option:class{constructor(label,value){this.textContent=label;this.value=value}},
    document:{createElement:()=>new Node(),hidden:false,addEventListener:(_,fn)=>visibility=fn},
    fetch:async(url,options)=>{
      calls++;
      assert.equal(url,'/api/board');
      assert.equal(options.headers['x-voice-token'],'test');
      return {ok:online,json:async()=>data};
    }
  });
  const board=new Workspace(get,'test');
  const tick=()=>new Promise(resolve=>setImmediate(resolve));
  assert.equal(calls,0);
  board.show(true);await tick();
  assert.match(get('boardMessage').textContent,/недоступна/);
  online=true;refresh();await tick();
  assert.equal(get('boardRows').children.length,2);
  assert.equal(get('boardRows').children[0].children[0].textContent,data.tasks[1].title);
  get('boardState').value='done';get('boardState').onchange();
  assert.equal(get('boardRows').children.length,1);
  get('boardProject').value='two';get('boardProject').onchange();
  assert.equal(get('taskTotal').textContent,1);
  assert.equal(get('rosterTotal').textContent,0);
  get('boardAgents').onclick();
  assert.match(get('boardMessage').textContent,/нет агентов/);
  get('boardProject').value='one';get('boardProject').onchange();
  assert.equal(get('boardRows').children[0].children[0].textContent,'Mia');
  online=false;refresh();await tick();
  assert.match(get('boardSync').textContent,/Нет связи/);
  assert.equal(calls,3);
  board.show(false);visibility();await tick();
  assert.equal(calls,3);
});
