import {test} from 'node:test';
import assert from 'node:assert/strict';
import {Backlog} from '../src/holostark/ui/workspace.js';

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
  const backlog=new Backlog(get,'example',{sync(){}});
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

test('a spoken report supersedes a pending refresh and survives switching canvases', async t=>{
  const {Analytics}=await import('../src/holostark/ui/analytics.js');
  const nodes=new Map();
  const get=id=>{
    if(!nodes.has(id))nodes.set(id,new Node());
    return nodes.get(id);
  };
  get('reportProject').add=option=>get('reportProject').append(option);
  globalThis.Option=class{constructor(title,value){this.title=title;this.value=value}};
  globalThis.ResizeObserver=class{observe(){}};
  globalThis.document={createElement:()=>new Node()};
  const requests=[];
  t.mock.method(globalThis,'fetch',(url,options)=>new Promise(resolve=>{
    requests.push({url,options,resolve});
  }));
  const chart=new Analytics(get,'example');
  chart.show(true);
  assert.equal(requests.length,1);
  assert.equal(requests[0].options.headers['X-Voice-Token'],'example');
  const spoken={metric:'agents',sampled_ms:123,projects:[],project:'',channels:0,
    agents:{},tasks:{},completed_percent:null};
  chart.receive(spoken);
  assert.ok(requests[0].options.signal.aborted);
  requests[0].resolve({ok:true,json:async()=>({...spoken,metric:'tasks'})});
  await new Promise(resolve=>setImmediate(resolve));
  chart.show(false);
  chart.show(true);
  assert.equal(requests.length,1);
  assert.equal(get('agentMetric')['aria-pressed'],'true');
  assert.equal(get('numbers').hidden,false);
  assert.equal(get('plots').hidden,true);
  assert.match(get('reportState').textContent,/нет агентов/);
  chart.clear();
  assert.equal(get('numbers').hidden,true);
});
