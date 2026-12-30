import {test} from 'node:test';
import assert from 'node:assert/strict';
import {AgentControls} from '../src/holostark/ui/controls.js';
import {setLanguage} from '../src/holostark/ui/i18n.js';

class Node {
  children = [];
  value = '';
  dataset = {};
  setAttribute(key,value) { this[key]=value; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children=nodes; }
  get firstElementChild() { return this.children[0]; }
  get lastElementChild() { return this.children.at(-1); }
  get text() { return [this.textContent,...this.children.map(n=>n.text)].join(' '); }
  get all() { return [this,...this.children.flatMap(n=>n.all)]; }
}

async function setup(t,request,manual=true) {
  globalThis.document={createElement:()=>new Node()};
  const {AgentCatalogView}=await import('../src/holostark/ui/catalog.js');
  const nodes=new Map();
  const $=key=>{
    if(!nodes.has(key))nodes.set(key,new Node());
    return nodes.get(key);
  };
  const board={$,feed:{request},channels:[{run:'team',title:'General',project:{title:'Alpha'}}],
    data:{cards:[]},modal:()=>new Node()};
  const catalog=new AgentCatalogView(board);
  const control=new AgentControls($,board.feed,{manual,catalog});
  t.after(()=>{control.show(false);setLanguage('ru',false)});
  control.select('','agents');
  control.show(true);
  await new Promise(resolve=>setImmediate(resolve));
  return {$,control,catalog,board};
}

const first={name:'News',run:'team',agent:'worker',id:'local-news',type:'local',state:'enabled',
  actions:['start','pause'],sources:['local','workspace'],report:{ts:2000,note:'Delivered',state:'done'}};
const second={name:'News',run:'archive',agent:'worker',type:'observer',state:'working',
  actions:[],sources:['rethinkdb'],report:{ts:3100,title:'Other channel',state:'working'}};

test('catalog filters by project and capability, keeps source and lifecycle separate from reports',async t=>{
  const calls=[];
  const {$,control}=await setup(t,async(path,body)=>{
    calls.push([path,body]);
    return {items:[first,second],unavailable:['health']};
  });
  assert.deepEqual(calls,[['/catalog',null]]);
  const list=$('catalogItems');
  assert.equal(list.children.length,2);
  assert.match(list.children[0].text,/Delivered/);
  assert.match(list.children[0].text,/SDK/);
  assert.match(list.children[0].text,/Workspace/);
  assert.match(list.children[1].text,/Только наблюдение/);
  assert.match(list.children[1].text,/Other channel/);
  assert.equal(list.children[1].all.some(b=>b.dataset.action),false);
  assert.equal($('catalogNotice').hidden,false);
  assert.equal($('agentControls').hidden,true);
  $('catalogSearch').value='aLpHa';
  $('catalogSearch').oninput();
  assert.equal(list.children.length,1);
  assert.deepEqual(list.all.filter(b=>b.dataset.action).map(b=>b.dataset.action),['start','pause']);
  setLanguage('en',false);
  control.select('','agents');
  assert.equal($('catalogSearch').value,'aLpHa');
  assert.equal(list.children.length,1);
  setLanguage('ru',false);
  $('catalogSearch').value='';
  $('catalogFilter').value='observer';
  $('catalogFilter').onchange();
  assert.equal(list.children.length,1);
  setLanguage('en',false);
  control.select('','agents');
  assert.match(list.text,/Observe only/);
  assert.doesNotMatch(list.text,/Delivered/);
  await control.change(second,{action:'start'});
  await control.change(first,{action:'stop'});
  assert.equal(calls.length,1);
});

test('read-only catalog never polls controls and stale responses cannot replace a different channel',async t=>{
  const calls=[];
  let finish;
  const {$,control}=await setup(t,path=>{
    calls.push(path);
    if(path==='/catalog')return new Promise(resolve=>{finish=resolve});
    return {items:[second],unavailable:[]};
  },false);
  control.select('archive','agents');
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(calls,['/catalog','/catalog?run=archive']);
  finish({items:[first],unavailable:[]});
  await new Promise(resolve=>setImmediate(resolve));
  assert.match($('catalogItems').text,/Other channel/);
  control.select('','board');
  assert.equal(calls.length,2);
  assert.equal($('agentControls').hidden,true);
});

test('the run list targets the exact pair and opens calls for recorded executions only',async t=>{
  const calls=[];
  const {catalog,board}=await setup(t,path=>{
    calls.push(path);
    return path==='/catalog'?{items:[first],unavailable:[]}:{items:[
      {execution:'one',mode:'activity',trace:true,state:'done',started_ms:2000,note:'Indexed'},
      {execution:'two',mode:'sdk',trace:false,state:'done',started_ms:1000,note:'Published'}
    ],unavailable:[]};
  });
  let opened;
  board.executions={trace:job=>{opened=job}};
  const fields=new Node();
  board.modal=()=>fields;
  await catalog.history(first);
  assert.equal(calls.at(-1),'/catalog/history?run=team&agent=worker');
  assert.match(fields.text,/Indexed/);
  assert.match(fields.text,/Published/);
  const trace=fields.all.filter(b=>b.className==='trace-link');
  assert.equal(trace.length,1);
  trace[0].onclick();
  assert.equal(opened.run,'team');
  assert.equal(opened.execution,'one');
  assert.equal(opened.agent,'worker');
});


test('agent names open a profile only when it is present in the selected workspace',async t=>{
  const item={...first,callsign:'Digest'};
  const {$,control,board}=await setup(t,()=>({items:[item],unavailable:[]}));
  const identity=()=>$('catalogItems').all.find(n=>n.className==='catalog-profile');
  assert.equal(identity(),undefined);
  let profile;
  board.details=row=>{profile=row};
  board.data.cards=[{agent:'worker',run:'another',callsign:'Digest'},{agent:'worker',run:'team',callsign:'Digest'}];
  control.render();
  assert.equal(identity().textContent,'News');
  identity().onclick();
  assert.equal(profile.run,'team');
});


test('returning from the assistant clears control rows before opening the catalog',async t=>{
  const paths=[];
  const {sources,report,...controlRow}=first;
  const {$,control}=await setup(t,path=>{
    paths.push(path);
    return path==='/controls'?[controlRow]:{items:[first],unavailable:[]};
  });
  control.select('','board');
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal($('agentControls').hidden,false);
  control.show(false);
  control.select('','agents');
  assert.equal($('catalogItems').children.length,0);
  control.show(true);
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(paths,['/catalog','/controls','/catalog']);
  assert.match($('catalogItems').text,/Delivered/);
});


test('a configured process is visible with zero SDK folders and filters do not trigger onboarding',async t=>{
  const process={...first,type:'process',state:'running',sources:['process'],actions:['stop']};
  const {$,control,board}=await setup(t,()=>({items:[process],unavailable:[]}));
  board.localAgents=true;
  control.render();
  assert.equal($('team').hidden,false);
  assert.equal($('firstAgent').hidden,true);
  assert.match($('summary').text,/Управляемые · 1/);
  $('catalogSearch').value='missing';
  $('catalogSearch').oninput();
  assert.equal($('team').hidden,false);
  assert.equal($('firstAgent').hidden,true);
  control.items=[];
  control.render();
  assert.equal($('team').hidden,true);
  assert.equal($('firstAgent').hidden,false);
});


test('legacy timestamps cannot hide controls and a real queued execution keeps its title',async t=>{
  const queued={...second,state:'queued',report:{state:'queued',title:'Index next batch',ts:20}};
  const {$,control}=await setup(t,()=>({items:[first,queued],unavailable:[]}));
  assert.match($('catalogItems').text,/Index next batch/);
  control.items=[first,{...second,report:{...second.report,ts:9e18}}];
  control.render();
  assert.match($('catalogItems').text,/Other channel/);
  assert.ok($('catalogItems').all.some(b=>b.dataset.action==='start'));
});
