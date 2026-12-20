import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {fileURLToPath, pathToFileURL} from 'node:url';
const ui=fileURLToPath(new URL("../src/holostark/ui/", import.meta.url));
const html=readFileSync(ui+"index.html","utf8");
let current=0, tick, socket, now=1_000_000;
Date.now=()=>now;
class Element {
  constructor(id){
    this.id=id;this.value='';this.dataset={};this.options=[];
    this.classList={add(){},remove(){},toggle(){},contains:()=>false};
    this.children=[];this.lastChild={};this.nodes=new Map();this.hidden=false;
    this.textContent='';this.style={};
  }
  getContext(){return {}}
  add(option){this.options.push(option); if(this.options.length===1)this.value=option.value}
  querySelector(key){if(!this.nodes.has(key))this.nodes.set(key,new Element(key)); return this.nodes.get(key)}
  setAttribute(k,v){this[k]=v}
  removeAttribute(k){delete this[k]}
  append(...nodes){this.children.push(...nodes);this.firstChild??=nodes[0]}
  showModal(){this.open=true}
  close(){this.open=false;this.onclose()}
  remove(){}
  replaceChildren(){this.firstChild=null}
  click(){return this.onclick()}
}
class Socket {
  static OPEN=1;
  constructor(url){
    this.url=url;this.readyState=0;this.sent=[];socket=this;
    queueMicrotask(()=>{this.readyState=1;this.onopen();this.incoming({type:'ready'})})
  }
  send(raw){this.sent.push(JSON.parse(raw))}
  incoming(event){this.onmessage({data:JSON.stringify(event)})}
  close(){this.readyState=3;this.onclose()}
}
const preferences=new Map();
let elements, fixtures;
const $=id=>{if(!elements.has(id))throw Error("Bad id "+id);return elements.get(id)};
Object.assign(globalThis,{
  matchMedia:()=>({matches:true}),requestAnimationFrame:()=>{},setInterval:cb=>tick=cb,
  document:{body:{dataset:{view:'voice'}},querySelector:()=>({content:'dummy'}),querySelectorAll:()=>[],
            getElementById:$,createElement:tag=>new Element(tag),createTextNode:()=>({appendData(){}})},
  window:{addEventListener(){}},location:{host:'test.invalid',hash:'#voice'},
  Option:class{constructor(title,value){this.value=value}},WebSocket:Socket,
  localStorage:{getItem:k=>preferences.get(k)??null,setItem:(k,v)=>preferences.set(k,v)},
  fetch:async()=>({ok:true,json:async()=>fixtures})
});
async function boot(overrides={}){
  fixtures={default_speech:'off',default_asr:'jarvis',profile:{ready:true,count:3},
            devices:{mic:{name:'stub'}},shortcuts:{'включи экран':'screen'},
            providers:{text:{codex:'Codex'},speech:{drama3:'Drama 3'},asr:{gigaam:'GigaAM',jarvis:'Jarvis'}},...overrides};
  elements=new Map([...html.matchAll(/id="([^"]+)"/g)].map(([,id])=>[id,new Element(id)]));
  $('source').add({value:'windows'});$('source').add({value:'browser'});
  await import(pathToFileURL(ui+'console.js').href+'?holo='+(++current));
  assert.equal($('linkState').textContent,'На связи');
}
async function listen(seconds=null){
  await $('listen').click();
  const {mic_id}=socket.sent.at(-1);
  assert.ok(Number.isInteger(mic_id));
  assert.deepEqual(socket.sent.at(-1),{type:'mic',source:'windows',mic_id});
  socket.incoming({type:'listening',seconds});
  assert.equal($('mic-status').hidden,false);
  assert.equal($('mic-mode').textContent,'Жду «Джарвис»');
}
const result=(extra={})=>socket.incoming({type:'result',score:.99,matched:true,wake:true,follow_up_seconds:180,text:'Джарвис',...extra});
const time=s=>{now+=s*1000;tick()};
const waiting=()=>{assert.equal($('mic-mode').textContent,'Жду «Джарвис»');assert.equal($('mic-timer').hidden,true)};
const active=(timeout='03:00')=>{
  assert.equal($('mic-mode').textContent,'Можно без имени');
  assert.equal($('mic-timer').hidden,false);
  assert.equal($('mic-timer').textContent,timeout);
};
test('a configured server-side wake detector does not prevent connecting',async()=>{
  await boot({default_speech:'drama3',providers:{
    text:{codex:'Codex'},speech:{drama3:'Drama 3'},asr:{jarvis:'Jarvis'},wake:{'jarvis-v2':'Jarvis v2'}
  }});
  assert.equal(socket.sent[0].asr,'jarvis');
  assert.equal(socket.sent[0].speech,'drama3');
  assert.equal(socket.sent[0].wake,undefined);
});
test('ASR migration and explicit choice require confirmation',async()=>{
  preferences.set('holostark.asr','gigaam');await boot();assert.equal(socket.sent[0].asr,'jarvis');
  $('asr').value='gigaam';$('asr').onchange();socket.incoming({type:'provider',message:'rejected'});
  assert.equal($('asr').value,'jarvis');
  $('asr').value='gigaam';$('asr').onchange();socket.incoming({type:'provider',kind:'asr',key:'gigaam'});
  await boot();assert.equal(socket.sent[0].asr,'gigaam');
  preferences.clear();await boot({default_asr:'missing'});assert.equal(socket.sent[0].asr,'gigaam');
});
test('bare wake opens dialogue, unverified or rejected phrases cannot activate, long session and server timeout',async()=>{
  await boot();await listen();waiting();
  assert.match($('privacy').textContent,/до ручного отключения/);
  result({matched:false});waiting();result({wake:false,follow_up:false});waiting();
  assert.match($('notice').textContent,/Голос узнал/);
  result({awaiting_command:true});active();assert.equal($('notice').hidden,true);
  socket.incoming({type:'turn',text:'Джарвис.'});
  socket.incoming({type:'delta',text:'Слушаю, сэр.',ms:1});
  socket.incoming({type:'done',follow_up_seconds:180});
  time(5);active('02:55');
  result({wake:false,follow_up:false});active('02:55');
  assert.match($('notice').textContent,/Не разобрал фразу/);
  assert.equal(socket.sent.length,2);time(174);active('00:01');time(1);waiting();
  assert.equal($('listen').querySelector('span').textContent,'Выключить микрофон');
  socket.incoming({type:'follow_up',seconds:180});active();
  socket.incoming({type:'follow_up',seconds:0});waiting();
});
test('a bare wake plays PCM and the next voice command can interrupt playback',async t=>{
  const played=[];
  t.after(()=>{delete globalThis.AudioContext});
  globalThis.AudioContext=class {
    state='running';currentTime=0;
    createBuffer(channels,size,rate){
      const data=new Float32Array(size);
      return {duration:size/rate,getChannelData:()=>data};
    }
    createBufferSource(){
      return {connect(){},disconnect(){},start(){played.push(this)},stop(){this.stopped=true}};
    }
  };
  await boot({default_speech:'drama3'});await listen();
  result({awaiting_command:true});
  socket.incoming({type:'turn',text:'Джарвис.'});
  socket.incoming({type:'delta',text:'Слушаю, сэр.',ms:1});
  socket.incoming({type:'audio',rate:44100,ms:120});
  socket.onmessage({data:new Int16Array([16384,-8192]).buffer});
  socket.incoming({type:'done',follow_up_seconds:180});
  assert.equal($('name').textContent,'Говорю');
  assert.deepEqual([...played[0].buffer.getChannelData(0)],[.5,-.25]);
  result({wake:false,follow_up:true,text:'Слышишь?'});
  assert.equal(played[0].stopped,true);
  active();
  socket.incoming({type:'turn',text:'Найди информацию'});
  socket.incoming({type:'activity',stage:'tool_started',tool:'web'});
  socket.incoming({type:'audio',rate:44100,cue:true});
  socket.onmessage({data:new Int16Array([1,2]).buffer});
  assert.equal($('timing').textContent,'Ищу в интернете…');
  assert.equal(played.length,2);
  result({wake:false,follow_up:true,text:'Подожди'});
  assert.equal(played[1].stopped,true);
  socket.onmessage({data:new Int16Array([3,4]).buffer});
  socket.incoming({type:'cancelled',follow_up_seconds:180});
  active();
  assert.equal(played.length,2);
  socket.incoming({type:'turn',text:'Следующий'});
  socket.incoming({type:'audio',rate:44100,ms:100});
  socket.onmessage({data:new Int16Array([3,4]).buffer});
  socket.incoming({type:'done',playback_id:'ended'});
  assert.equal(socket.sent.length,2);
  played[2].onended();
  assert.deepEqual(socket.sent.at(-1),{type:'played',playback_id:'ended'});
  socket.incoming({type:'turn',text:'Снова'});
  socket.incoming({type:'audio',rate:44100,ms:100});
  socket.onmessage({data:new Int16Array([3,4]).buffer});
  socket.incoming({type:'done',playback_id:'cancelled'});
  socket.incoming({type:'interrupt'});
  assert.ok(played[3].stopped);
  assert.equal(played[3].onended,null);
  assert.equal(socket.sent.length,3);
});
test('follow-up without name interrupts without sending anything, server done renews',async()=>{
  await boot();await listen();result({text:'Джарвис, привет'});active();
  socket.incoming({type:'turn',text:'Джарвис, привет'});time(20);active('02:40');
  socket.incoming({type:'done',follow_up_seconds:180});active();
  socket.incoming({type:'turn',text:'old'});time(5);assert.equal($('name').textContent,'Думаю…');
  result({wake:false,follow_up:true,text:'включи экран'});active();assert.equal($('name').textContent,'Думаю…');
  result({wake:false,follow_up:true,text:'замени ответ'});active();assert.equal($('name').textContent,'Слушаю');
  assert.equal(socket.sent.length,2);
  result({wake:false,follow_up:true,text:'стоп',follow_up_seconds:0});waiting();
  socket.incoming({type:'cancelled'});waiting();
});
test('cancel/reset/mute/disconnect clear session, late done ignored',async()=>{
  await boot();await listen();result();active();socket.incoming({type:'turn',text:'x'});
  $('interrupt').click();waiting();socket.incoming({type:'done',follow_up_seconds:180});waiting();
  result();active();$('clear').click();waiting();
  result();active();await $('listen').click();assert.equal($('mic-status').hidden,true);
  assert.doesNotMatch($('privacy').textContent,/до ручного отключения/);
  await listen();waiting();result();active();socket.close();assert.equal($('mic-status').hidden,true);
  await listen();waiting();
});
test('legacy finite mic limit and ASR defaults survive disabled storage',async t=>{
  const storage={...localStorage};
  t.after(()=>Object.assign(localStorage,storage));
  localStorage.getItem=localStorage.setItem=()=>{throw Error('disabled')};
  await boot();assert.equal(socket.sent[0].asr,'jarvis');await listen(120);
  assert.equal($('mic-timer').textContent,'02:00');time(61);assert.equal($('mic-timer').textContent,'00:59');
  socket.incoming({type:'muted'});assert.equal($('mic-status').hidden,true)
});
test('confirmed capabilities and tool activity follow the connected harness',async()=>{
  await boot();
  assert.doesNotMatch($('privacy').textContent,/Веб-поиск включён/);
  socket.incoming({type:'ready',capabilities:{web_search:'live',read_board:true}});
  assert.match($('privacy').textContent,/Веб-поиск включён.*Доска доступна для чтения/);
  socket.incoming({type:'turn',text:'Найди информацию'});
  socket.incoming({type:'activity',stage:'tool_started',tool:'web'});
  assert.equal($('timing').textContent,'Ищу в интернете…');
  socket.incoming({type:'activity',stage:'tool_started',tool:'board'});
  assert.equal($('timing').textContent,'Читаю доску…');
  socket.close();
  assert.doesNotMatch($('privacy').textContent,/Веб-поиск включён/);
});
const dual={microphone:true,speaker_verification:false,profile:null,
  wake_detectors:{'jarvis-v2':'Jarvis v2','micro-wake-word':'microWakeWord'},default_wake:'micro-wake-word'};

test('a detector selection survives reload and stale microphone events cannot reset the next session',async()=>{
  await boot(dual);
  assert.equal(socket.sent[0].playback_ack,true);
  assert.equal($('listen').disabled,false);
  assert.equal($('wake').value,'micro-wake-word');
  $('wake').value='jarvis-v2';$('wake').onchange();
  await boot(dual);
  await $('listen').click();
  assert.deepEqual(socket.sent.at(-1),{type:'mic',source:'windows',wake:'jarvis-v2',mic_id:1});
  socket.incoming({type:'listening',mic_id:1,seconds:null});
  assert.equal($('wake').disabled,true);
  await $('listen').click();
  await $('listen').click();
  socket.incoming({type:'listening',mic_id:2,seconds:null});
  socket.incoming({type:'muted',mic_id:1});
  assert.equal($('name').textContent,'Слушаю');
  result({matched:false,follow_up_seconds:0});
  socket.incoming({type:'turn',text:'Джарвис'});
  assert.match($('mic-mode').textContent,/Стоп/);
  socket.incoming({type:'done',playback_id:'text'});
  assert.deepEqual(socket.sent.at(-1),{type:'played',playback_id:'text'});
  waiting();
  socket.incoming({type:'follow_up',seconds:15,mic_id:2});
  active('00:15');
  preferences.clear();
});

test('same utterance comparison counts hits and false triggers separately and never resumes dialogue',async()=>{
  await boot(dual);
  const dialogue=socket;
  await $('listen').click();
  dialogue.incoming({type:'listening',seconds:null,mic_id:1});
  $('compare').click();
  assert.equal($('trial-start').hidden,true);
  $('trial-mute').click();
  assert.deepEqual(dialogue.sent.at(-1),{type:'mute',mic_id:1});
  const [a,b]=$('trial-results').children;
  const count=(card,idx)=>card.children[idx].firstChild.textContent;
  async function trial(kind){
    $('trial-kind').value=kind;
    await $('trial-start').click();
    assert.equal(socket.url,'ws://test.invalid/compare-wake');
    assert.deepEqual(socket.sent,[{token:'dummy',source:'windows'}]);
    socket.incoming({type:'listening',seconds:10});
  }
  await trial('positive');
  socket.incoming({type:'comparison',seconds:1,hits:{'jarvis-v2':true,'micro-wake-word':false}});
  assert.equal(count(a,2),'1 / 1');assert.equal(count(b,2),'0 / 1');
  await trial('negative');
  socket.incoming({type:'comparison',seconds:.8,hits:{'jarvis-v2':false,'micro-wake-word':true}});
  assert.equal(count(a,3),'0 / 1');assert.equal(count(b,3),'1 / 1');
  a.children[4].click();
  assert.equal($('wake').value,'jarvis-v2');
  assert.equal(a.children[4]['aria-pressed'],'true');
  assert.equal(b.children[4]['aria-pressed'],'false');
  await trial('positive');
  socket.incoming({type:'error',message:'timeout'});
  await trial('positive');
  socket.incoming({type:'comparison',seconds:1,hits:{'jarvis-v2':true}});
  assert.equal(count(a,2),'1 / 1');
  await trial('positive');
  $('trial-cancel').click();
  socket.incoming({type:'comparison',seconds:1,hits:{'jarvis-v2':true,'micro-wake-word':true}});
  assert.equal(count(b,2),'0 / 1');
  $('trial-reset').click();
  assert.equal(count(a,2),'—');assert.equal(count(b,3),'—');
  await trial('negative');
  $('trial-close').click();
  assert.equal(socket.readyState,3);
  assert.equal(dialogue.sent.length,3);
  preferences.clear();
});

test('closing a comparison while waiting for permission releases the late browser stream',async t=>{
  await boot({...dual,devices:null});
  const dialogue=socket, previous=Object.getOwnPropertyDescriptor(navigator,'mediaDevices');
  let release,stopped=0;
  Object.defineProperty(navigator,'mediaDevices',{configurable:true,value:{
    getUserMedia:()=>new Promise(resolve=>{release=resolve})
  }});
  t.after(()=>{
    if(previous)Object.defineProperty(navigator,'mediaDevices',previous);
    else delete navigator.mediaDevices;
  });
  $('compare').click();
  const attempt=$('trial-start').click();
  $('trial-close').click();
  const track={stop(){stopped++}};
  release({getTracks:()=>[track],getAudioTracks:()=>[track]});
  await attempt;
  assert.equal(stopped,1);
  assert.equal(socket,dialogue);
  assert.equal(dialogue.sent.length,1);
});
