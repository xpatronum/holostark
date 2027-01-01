import {test} from 'node:test';
import assert from 'node:assert/strict';
import {HoloStar} from '../src/holostark/ui/display.js';
import {renderAnswer} from '../src/holostark/ui/answer.js';

class Element {
  children=[];
  get firstChild(){return this.children[0]}
  dataset={};
  style={};
  classList={toggle(){}};
  isConnected=true;
  append(...items){this.children.push(...items)}
  replaceChildren(...items){this.children=items}
  prepend(...items){this.children.unshift(...items)}
  setAttribute(name,value){this[name]=value}
  removeAttribute(name){delete this[name]}
}

function setup(){
  const nodes=new Map();
  const get=id=>{
    if(!nodes.has(id))nodes.set(id,new Element());
    return nodes.get(id);
  };
  const observers=[];
  class Observer {
    constructor(cb){this.notify=cb}
    observe(){}
    disconnect(){this.disconnected=true}
  }
  Object.assign(globalThis,{
    document:{
      createElement:tag=>Object.assign(new Element(),{tag}),
      createTextNode:()=>({appendData(){}}),
      head:{append:script=>script.onload()}
    },
    location:{hash:'#voice'},
    history:{replaceState:(_,__,hash)=>{location.hash=hash},
      pushState(_,__,hash){this.previous=location.hash;location.hash=hash}},
    window:{addEventListener(){},Plotly:{
      react:(plot,data)=>{plot.data=data;plot.drawCount=(plot.drawCount||0)+1},
      purge:plot=>{plot.data=null}
    }},
    getComputedStyle:()=>({getPropertyValue:()=>'#333'}),
    ResizeObserver:Observer,
    IntersectionObserver:class extends Observer {
      observe(){observers.push(this)}
      show(isIntersecting){this.notify([{isIntersecting}])}
    }
  });
  const display=new HoloStar(get);
  const event=(type,fields)=>display.handle({type,...fields});
  function complete(text){
    event('delta',{text});
    event('text_done');
    const message=new Element();
    display.attach(message,text);
    event('done');
    return message;
  }
  return {get,display,event,complete,observers};
}

function chart(name,series=[{type:'bar',name:'A',x:[1,2,3],y:[2,null,6]}]){
  const axis={title:{text:'Units'}};
  const layout={title:{text:name},annotations:[],xaxis:axis,yaxis:axis};
  return {view:'report',report:{kind:'python',source:'<source>',figure:{data:series,layout}}};
}

test('inline and expanded chart titles preserve the subtitle through Plotly redraws',()=>{
  const {event,get,complete,observers}=setup();
  const title=String.raw`Запросы \<br\>\<sup\>Время | Задержка\</sup\>`;
  event('turn');
  event('display',chart(title));
  const [head,,,foot]=complete('Результат').children[0].children;
  function check(node){
    const [label,br,caption]=node.children;
    assert.equal(label,'Запросы ');
    assert.equal(br.tag,'br');
    assert.equal(caption.tag,'small');
    assert.deepEqual(caption.children,['Время | Задержка']);
  }
  check(head.children[0]);
  observers[0].show(true);
  check(head.children[0]);
  foot.children[1].onclick();
  check(get('pythonTitle'));
});

test('only plain formatting markers produce nodes and inline powers stay superscripts',()=>{
  setup();
  const node=new Element();
  const literal='<img src=x><sup style="color:red">text</sup>';
  renderAnswer(node,'x<sup>2</sup>&lt;br/&gt;`<br>` '+literal);
  const tags=node.children.filter(x=>typeof x!=='string').map(x=>x.tag);
  assert.deepEqual(tags,['sup','br']);
  assert.deepEqual(node.children[1].children,['2']);
  assert.equal(node.children.slice(3).join(''),'`<br>` '+literal);
});

test('a report stays in chat and the expanded view uses the selected turn',async()=>{
  const {get,event,complete,display,observers}=setup();
  event('turn');
  event('display',chart('draft'));
  event('display',chart('first'));
  const message=complete('first answer');
  const [head,graph,summary,foot]=message.children[0].children;
  assert.equal(get('display').hidden,true);
  assert.equal(head.children[0].textContent,'first');
  assert.equal(foot.children[0].textContent,'<source>');
  assert.equal(summary.hidden,true);
  head.children[1].children[1].onclick();
  assert.equal(graph.hidden,true);
  assert.equal(summary.hidden,false);
  assert.deepEqual(summary.children[1].children.map(metric=>metric.children[0].textContent),['4','2','6']);

  event('turn');
  event('display',chart('second'));
  complete('second answer');
  assert.equal(observers.length,2);
  foot.children[1].onclick();
  assert.equal(get('display').hidden,false);
  assert.equal(get('screenText').textContent,'first answer');
  assert.equal(get('pythonTitle').textContent,'first');
  const stats=get('pythonChart').children[0];
  assert.equal(stats.children[1].className,'inline-stats');
  display.open('last');
  assert.equal(get('screenText').textContent,'second answer');
  assert.equal(get('pythonTitle').textContent,'second');
  assert.equal(stats.children.length,0);
});

test('visible charts release Plotly on hide, eviction and during a pending load',async()=>{
  const {display,event,complete,observers}=setup();
  event('turn');
  event('display',chart('A'));
  const message=complete('reply');
  const plot=message.children[0].children[1].children[0];
  const visible=observers[0];
  assert.equal(plot.data,undefined);
  visible.show(true);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(plot.drawCount,1);
  visible.show(false);
  assert.equal(plot.data,null);
  visible.show(true);
  display.detach(message);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(plot.drawCount,1);
  assert.equal(visible.disconnected,true);
  display.detach(new Element());
});

test('cancelled reports never reach another reply, explicit presentation still works',()=>{
  const {get,event,complete,observers}=setup();
  event('turn');
  event('display',chart('stale'));
  event('cancelled');
  event('turn');
  const message=complete('plain');
  assert.equal(message.children[0].className,'present');
  assert.equal(observers.length,0);
  event('turn');
  event('display',{view:'answer'});
  event('display',chart('explicit'));
  assert.equal(get('display').hidden,false);
  assert.equal(get('pythonTitle').textContent,'explicit');
  event('error');
  assert.equal(get('pythonChart').hidden,true);
  assert.equal(get('screenText').textContent,'plain');
});

test('project previews keep their metric and reopen the saved project snapshot',()=>{
  const {display,event,complete,get}=setup();
  display.analytics={show(){},receive(report){this.report=report}};
  display.projects={route(active){this.visible=active}};
  const report={metric:'agents',sampled_ms:1,project:'id',title:'<script>',agents:{working:2},
    tasks:{queued:3},completed_percent:0};
  event('turn');
  event('display',{view:'report',report});
  const message=complete('status');
  const [head,graph,summary,foot]=message.children[0].children;
  assert.equal(get('display').hidden,true);
  assert.equal(head.children[0].textContent,'Агенты · <script>');
  assert.equal(graph.children[0].children[1].value,2);
  assert.equal(summary.children[0].children[1].children[0].textContent,'0%');
  foot.children[1].onclick();
  assert.equal(display.analytics.report,report);
  assert.equal(location.hash,'#report');
  assert.equal(display.projects.visible,false);
  assert.equal(get('workspaceView').hidden,true);
});

test('mixed data use each series separately and preserve empty pie values',()=>{
  const {event,complete}=setup();
  event('turn');
  event('display',chart('mixed',[
    {type:'bar',name:'A',x:[0,1],y:[0,null]},
    {type:'pie',name:'B',labels:['X','Y'],values:[3,7]},
    {type:'pie',name:'C',labels:['X'],values:[null]}
  ]));
  const summary=complete('reply').children[0].children[2];
  const [a,valuesA,b,valuesB,c,empty]=summary.children;
  assert.equal(a.textContent,'A · Units');
  assert.equal(valuesA.children[0].children[0].textContent,'0');
  assert.equal(b.textContent,'B');
  assert.equal(valuesB.children[0].children[0].textContent,'5');
  assert.equal(c.textContent,'C');
  assert.equal(empty.textContent,'Нет числовых значений');
});

test('expanding the last reply binds the latest chart and drops it on a plain reply',()=>{
  const {event,get,complete}=setup();
  event('turn');
  event('display',chart('Chart A'));
  complete('answer A');
  event('navigate',{view:'last'});
  assert.equal(get('pythonTitle').textContent,'Chart A');
  event('navigate',{view:'voice'});
  event('turn');
  event('display',chart('Chart B'));
  complete('answer B');
  assert.equal(get('pythonChart').hidden,true);
  event('navigate',{view:'last'});
  assert.equal(get('screenText').textContent,'answer B');
  assert.equal(get('pythonTitle').textContent,'Chart B');
  assert.equal(get('pythonChart').hidden,false);
  event('turn');
  event('display',{view:'answer'});
  complete('plain C');
  assert.equal(get('pythonTitle').textContent,'');
  assert.equal(get('pythonChart').hidden,true);
  assert.equal(get('screenText').textContent,'plain C');
});

test('project-only navigation defers charts, failed or superseded board reads release their snapshot',()=>{
  const {display,event,get,complete}=setup();
  display.analytics={
    show(){},receive(report){this.report=report},clear(){this.report=null}
  };
  display.projects={route(){}};
  event('turn');
  event('display',chart('Chart A'));
  complete('answer A');
  event('navigate',{view:'screen'});
  assert.equal(display.inWorkspace,true);
  assert.equal(get('display').hidden,true);
  assert.equal(display.chart,undefined);
  location.hash='#voice';
  display.route();
  event('navigate',{view:'last'});
  assert.equal(get('pythonTitle').textContent,'Chart A');

  const report={metric:'tasks',project:'id'};
  for(const end of ['cancelled','error','turn']){
    event('turn');
    event('display',{view:'report',report});
    assert.equal(display.analytics.report,report);
    event(end);
    assert.equal(display.analytics.report,null);
    if(end==='turn'){
      assert.equal(get('pythonChart').hidden,true);
    }else{
      assert.equal(get('screenText').textContent,'answer A');
      assert.equal(get('pythonTitle').textContent,'Chart A');
      assert.equal(get('pythonChart').hidden,false);
    }
  }
});

test('a project deep link stays on the board through late assistant events',()=>{
  const {display,event,get}=setup();
  let active;
  display.projects={route(visible){active=visible}};
  const url=location.hash='#board?tab=agents&run=demo';
  display.route();
  event('turn');
  event('display',chart('Private chart'));
  event('display',{view:'card',title:'Result',text:'Assistant output'});
  event('activity',{stage:'subagent_started',run:'different'});
  for(const view of ['analytics','voice','screen','tasks','backlog','last'])
    event('navigate',{view});
  assert.equal(location.hash,url);
  assert.equal(get('workspaceView').hidden,false);
  assert.equal(get('display').hidden,true);
  assert.equal(active,true);
  assert.equal(display.chart,undefined);
  location.hash='#voice';
  display.route();
  assert.equal(get('workspaceView').hidden,true);
  assert.equal(active,false);
  event('navigate',{view:'roster'});
  assert.equal(location.hash,'#board?tab=agents');
  assert.equal(history.previous,'#voice');
  assert.equal(active,true);
});

test('without a board source the project screen cannot fall back to assistant reports',()=>{
  const {event,get,complete,display}=setup();
  event('turn');
  event('display',chart('Private chart'));
  complete('Reply');
  event('navigate',{view:'screen'});
  assert.equal(get('workspaceView').hidden,false);
  assert.equal(get('display').hidden,true);
  assert.equal(display.chart,undefined);
});
