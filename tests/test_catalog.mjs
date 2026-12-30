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
  replaceChild(node,old) { this.children[this.children.indexOf(old)]=node; }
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
  assert.match(fields.text,/Alpha \/ General \/ worker/);
  assert.equal(fields.firstElementChild.title,'team / worker');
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


test('overview uses the local SDK result without masking a newer independent report',async t=>{
  const sdk={...first,report:{...first.report,sdk_execution:'a'.repeat(32)}};
  const {$,control,board}=await setup(t,path=>path==='/controls'?[sdk]:{items:[sdk],unavailable:[]});
  setLanguage('en',false);
  control.select('','board');
  await new Promise(resolve=>setImmediate(resolve));
  const list=$('agentControls');
  assert.match(list.text,/Alpha \/ General \/ worker/);
  assert.equal(list.firstElementChild.firstElementChild.lastElementChild.title,'team / worker');
  board.channels[0].project.title='Renamed';
  control.render();
  assert.match(list.text,/Renamed \/ General \/ worker/);
  board.channels=[];
  control.render();
  assert.match(list.text,/team \/ worker/);
  assert.match(list.text,/Delivered/);
  assert.doesNotMatch(list.text,/first check/);
  const card={run:'team',agent:'worker',state:'working',ts:3100,note:'Old progress'};
  control.select('','board',[{...card,sdk_execution:sdk.report.sdk_execution}]);
  assert.match(list.text,/Delivered/);
  control.select('','board',[{...card,run:'archive'},{...card,ts:1999}]);
  assert.match(list.text,/Delivered/);
  control.select('','board',[{...card,sdk_execution:'b'.repeat(32),note:'New pass'}]);
  assert.match(list.text,/New pass/);
  control.items=[{...sdk,failed:true,report:{...sdk.report,state:'stopped',note:'Interrupted'}}];
  control.select('','board');
  assert.match(list.text,/Interrupted/);
  assert.doesNotMatch(list.text,/Could not start/);
});

test('an open profile loses its commands when the runtime releases the worker',async t=>{
  const delegate={...first,type:'delegate',state:'done',actions:['start','send'],provider:'demo'};
  const observer={...second,run:delegate.run};
  let item=delegate;
  const {control}=await setup(t,()=>({items:[item],unavailable:[]}));
  setLanguage('en',false);
  control.followup=()=>{};
  const profile=new Node();
  profile.isConnected=true;
  const actions=()=>profile.all.map(n=>n.dataset.action).filter(Boolean);
  control.details(profile,delegate);
  assert.deepEqual(actions(),['start','send']);
  item=observer;
  await control.refresh();
  assert.deepEqual(actions(),[]);
  assert.match(profile.text,/Reports only/);
  item=delegate;
  await control.refresh();
  assert.deepEqual(actions(),['start','send']);
  assert.doesNotMatch(profile.text,/Reports only/);
});

test('a failed refresh marks the last monitor sample as stale until recovery',async t=>{
  const health={name:'Monitor',run:'team',agent:'worker',checked_ms:2000,
    observation:{observed_ms:2000,summary:'All good',metrics:[],findings:[]}};
  let online=true;
  const {$,control}=await setup(t,()=>{
    if(!online)throw new Error('Offline');
    return {items:[{...first,health}],unavailable:[]};
  });
  const level=()=>$('catalogItems').all.find(n=>n.dataset.level).dataset.level;
  assert.equal(level(),'ok');
  online=false;
  await control.refresh();
  assert.equal(level(),'stale');
  online=true;
  await control.refresh();
  assert.equal(level(),'ok');
});

test('a changed report leaves neighboring buttons mounted',async t=>{
  const {$,control}=await setup(t,()=>({items:[first,second],unavailable:[]}));
  const list=$('catalogItems');
  const original=list.firstElementChild;
  list.replaceChildren=()=>assert.fail('Unchanged controls lost keyboard focus');
  control.items=[first,{...second,report:{...second.report,title:'New result'}}];
  control.render();
  assert.equal(list.firstElementChild,original);
  assert.match(list.text,/New result/);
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
