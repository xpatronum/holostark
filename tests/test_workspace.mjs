import {test} from 'node:test';
import assert from 'node:assert/strict';
import {setLanguage} from '../src/holostark/ui/i18n.js';
import {Backlog} from '../src/holostark/ui/workspace.js';

class Node {
  constructor(){this.value='';this.dataset={};this.children=[]}
  get childElementCount(){return this.children.length}
  setAttribute(k,v){this[k]=v}
  append(...children){this.children.push(...children)}
  replaceChildren(...children){this.children=children;this.value=children[0]?.value||''}
}
test('agent details use the configured channel and agent ID, even when callsigns collide',async()=>{
  const {AgentControls}=await import('../src/holostark/ui/controls.js');
  globalThis.document={createElement:()=>new Node()};
  const controls=new AgentControls(()=>new Node(),null);
  controls.online=true;
  controls.items=[{run:'a',agent:'worker',name:'Echo',id:'job',type:'process',state:'stopped'}];
  function details(run,agent,callsign){
    const node=new Node();
    node.isConnected=true;
    controls.details(node,{run,agent,callsign});
    return node.children[0]?.className;
  }
  assert.equal(details('a','worker','New name'),'agent-control');
  assert.notEqual(details('b','worker','Echo'),'agent-control');
  assert.notEqual(details('a','other','Echo'),'agent-control');
  assert.notEqual(details('a',undefined,'Echo'),'agent-control');
});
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

test('Python charts omit absent marker objects and render only the latest validated data', async () => {
  const {PythonChart}=await import('../src/holostark/ui/analytics.js');
  const nodes=new Map();
  const get=id=>{
    if(!nodes.has(id))nodes.set(id,new Node());
    return nodes.get(id);
  };
  const rendered=[];
  globalThis.document={createElement:()=>new Node(),head:{append:script=>script.onload()}};
  globalThis.window={Plotly:{
    react:(plot,traces,layout)=>{rendered.push({traces,layout});plot.data=traces},
    purge:plot=>{plot.data=null}
  }};
  globalThis.getComputedStyle=()=>({getPropertyValue:()=>"#fff"});
  globalThis.ResizeObserver=class{observe(){}};
  const axis={title:{text:'Units'}};
  const layout={title:{text:'Revenue'},xaxis:axis,yaxis:axis,annotations:[{x:2,y:2,text:'<a>low</a>'}],
    shapes:[{type:'rect',x0:1,x1:2,y0:0,y1:1,fillcolor:'red'}]};
  const series={type:'scatter',name:'A',x:[1,2,3],y:[3,2,4],mode:'lines'};
  const chart=new PythonChart(get);
  const stale=chart.draw({source:'ignored',figure:{data:[],layout}});
  await chart.draw({source:'input',figure:{data:[series,{...series,name:'plan',line:{dash:'dash'}}],layout}});
  await stale;
  assert.equal(rendered.length,1);
  assert.equal(get('pythonSource').textContent,'input');
  assert.equal(get('pythonError').hidden,true);
  assert.equal(Object.hasOwn(rendered[0].traces[0],'marker'),false);
  assert.equal(rendered[0].traces[1].line.dash,'dash');
  assert.equal(rendered[0].layout.shapes[0].layer,'below');
  assert.equal(rendered[0].layout.annotations[0].text,'&lt;a&gt;low&lt;/a&gt;');
  chart.clear();
  assert.equal(get('pythonPlot').data,null);
  assert.equal(get('pythonChart').hidden,true);
});

test('pause and resume follow the monitor even when its last task was blocked',async t=>{
  const {AgentControls}=await import('../src/holostark/ui/controls.js');
  globalThis.document={createElement:()=>new Node()};
  const host=new Node(), calls=[];
  let item={id:'watch',type:'monitor',name:'WATCH',agent:'a',run:'one',state:'enabled',actions:['pause']};
  const control=new AgentControls(()=>host,{request:async(path,body)=>{
    if(path==='/controls')return [item];
    calls.push([path,body]);
    item={...item,...(body.action==='pause'?{state:'paused',actions:['resume']}:{state:'enabled',actions:['pause']})};
    return item;
  }});
  t.after(()=>control.show(false));
  control.visible=control.online=true;
  control.items=[item];
  const cards=[{run:'one',agent:'a',state:'blocked',ts:1000,note:'Pending form'},
               {run:'two',agent:'a',state:'done',ts:1100,note:'Other channel'}];
  control.select('one','board',cards);
  const button=()=>host.children[0].children.find(node=>node.dataset.action);
  assert.equal(button().textContent,'Пауза');
  setLanguage('en',false);
  t.after(()=>setLanguage('ru',false));
  control.select('one','board',cards);
  assert.equal(button().textContent,'Pause');
  assert.equal(host.children[0].children.at(-1).children[1].textContent,'Pending form');
  await Promise.all([button().onclick(),control.change(item,{action:'pause'})]);
  assert.equal(button().textContent,'Resume');
  await button().onclick();
  assert.deepEqual(calls,[['/controls/watch',{action:'pause'}],['/controls/watch',{action:'resume'}]]);
  control.items=[{...item,state:'stopping',actions:[]}];
  control.select('one','board',cards);
  assert.equal(button(),undefined);
  assert.equal(host.children[0].dataset.state,'stopping');
});

test('only the built-in SDK project label follows the interface language', async t=>{
  const {ProjectBoard}=await import('../src/holostark/ui/holostar.js');
  const board=Object.create(ProjectBoard.prototype);
  board.data={projects:[{id:'local',title:'Local agents',chats:[{run:'demo',title:'My channel'}]}]};
  board.updateProjects();
  assert.equal(board.channels[0].project.title,'Local agents');
  board.localAgents=true;
  board.updateProjects();
  assert.equal(board.channels[0].project.title,'Локальные агенты');
  setLanguage('en',false);
  t.after(()=>setLanguage('ru',false));
  board.updateProjects();
  assert.equal(board.channels[0].project.title,'Local agents');
  assert.equal(board.channels[0].title,'My channel');
});

test('local controls keep running once distinct from resuming the schedule',async t=>{
  const {AgentControls}=await import('../src/holostark/ui/controls.js');
  globalThis.document={createElement:()=>new Node()};
  const host=new Node(), calls=[];
  let item={id:'news',type:'local',name:'News',agent:'news',run:'demo',state:'enabled',actions:['start','pause']};
  const control=new AgentControls(()=>host,{request:async(path,body)=>{
    if(path==='/controls')return [item];
    calls.push([path,body.action]);
    item={...item,state:{start:'running',pause:'paused',resume:'enabled'}[body.action],
      actions:{start:['pause'],pause:['resume'],resume:['start','pause']}[body.action]};
    return item;
  }});
  t.after(()=>control.show(false));
  control.visible=control.online=true;
  control.items=[item];
  const reports=[{run:'demo',agent:'news',state:'done',ts:4000,note:'2 matches'},
                 {run:'archive',agent:'news',state:'blocked',ts:5000,note:'Wrong channel'}];
  control.select('demo','agents',reports);
  const buttons=()=>host.children[0].children.at(-1).children.filter(b=>b.dataset.action);
  assert.equal(host.children[0].children[2].children.at(-1).textContent,'2 matches');
  assert.deepEqual(buttons().map(b=>b.dataset.action),['start','pause']);
  assert.deepEqual(buttons().map(b=>b.textContent),['Запустить','Пауза']);
  setLanguage('en',false);
  t.after(()=>setLanguage('ru',false));
  control.select('demo','agents',reports);
  assert.deepEqual(buttons().map(b=>b.textContent),['Run','Pause']);
  await buttons()[1].onclick();
  assert.deepEqual(buttons().map(b=>b.dataset.action),['resume']);
  assert.equal(buttons()[0].textContent,'Resume');
  await buttons()[0].onclick();
  assert.deepEqual(calls.map(c=>c[1]),['pause','resume']);
  await buttons()[0].onclick();
  assert.deepEqual(buttons().map(b=>b.dataset.action),['pause']);
  control.select('archive','agents',reports);
  assert.equal(host.hidden,true);
});

test('an idle listener waits between callbacks and only shows the actions the board owns',async t=>{
  const {AgentControls}=await import('../src/holostark/ui/controls.js');
  globalThis.document={createElement:()=>new Node()};
  const controls=new AgentControls(()=>new Node(),null);
  controls.online=true;
  const item={id:'analyst',type:'local',agent:'analyst',name:'Analyst',run:'demo',event_driven:true,
    state:'listening',actions:['pause']};
  controls.items=[item];
  assert.deepEqual(controls.activeLocals(),[]);
  const row=controls.row(item);
  assert.equal(row.children[1].textContent,'Ждёт события');
  assert.deepEqual(row.children.at(-1).children.map(b=>b.dataset.action),['pause']);
  setLanguage('en',false);
  t.after(()=>setLanguage('ru',false));
  assert.equal(controls.row(item).children[1].textContent,'Listening');
  const paused=controls.row({...item,state:'paused',actions:['resume','stop']});
  assert.deepEqual(paused.children.at(-1).children.map(b=>b.textContent),['Resume','Stop']);
  const offline=controls.row({...item,state:'unavailable',actions:[],requires_socket:true});
  assert.match(offline.children[2].children[0].textContent,/workspace socket/);
});

test('monitor switches use fixed keys and inbox polling stays in the active channel', async t=>{
  const {AgentControls} = await import('../src/holostark/ui/controls.js');
  globalThis.document = {createElement:()=>new Node()};
  const nodes = new Map();
  const get = key=>{
    if(!nodes.has(key))nodes.set(key,new Node());
    return nodes.get(key);
  };
  const item={run:'project',agent:'worker',name:'WATCH',type:'monitor',id:'watch',
    state:'enabled',inbox:true,options:[{key:'scan',label:'Scan',enabled:false}]};
  const question={id:'one',channel:'Team',sender:'Example',subject:'Demo',question:'Question',status:'open'};
  const calls=[];
  const feed={request:async (url,body)=>{
    calls.push([url,body]);
    if(url==='/controls')return [item];
    if(url.endsWith('/settings'))return item;
    if(!body)return [{...question}];
    question.status='queued';
    return {status:'queued'};
  }};
  const control = new AgentControls(get,feed);
  t.after(()=>control.show(false));
  control.visible=control.online=true;
  control.items=[item];
  control.select('','agents');
  const row=()=>get('agentControls').children[0];
  const option=row().children[1].children[0];
  assert.equal(option.role,'switch');
  assert.equal(option['aria-checked'],'false');
  assert.equal(calls.length,0);
  await option.onclick();
  assert.deepEqual(calls[0],['/controls/watch/settings',{key:'scan',enabled:true}]);
  control.select('project','board');
  await new Promise(resolve=>setImmediate(resolve));
  const box=control.inboxes.get('watch');
  const card=box.cards.get('one');
  card.input.value='Test draft';
  card.input.oninput();
  await box.refresh();
  assert.equal(box.cards.get('one'),card);
  assert.equal(card.input.value,'Test draft');
  control.select('','agents');
  assert.equal(box.node.hidden,true);
  assert.ok(row().children.some(node=>node.href==='#board?run=project'));
  control.select('project','board');
  await new Promise(resolve=>setImmediate(resolve));
  await Promise.all([card.submit(),card.submit()]);
  assert.deepEqual(calls.filter(([url,body])=>url.endsWith('/inbox')&&body),
    [['/controls/watch/inbox',{id:'one',answer:'Test draft'}]]);
  assert.equal(card.input.value,'');
  assert.equal(card.send.disabled,true);
  control.show(false);
  assert.equal(box.visible,false);
  assert.ok(box.controller.signal.aborted);
});
