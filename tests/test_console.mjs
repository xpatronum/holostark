import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {fileURLToPath, pathToFileURL} from 'node:url';
import {reactor} from '../src/holostark/ui/reactor.js';
const ui=fileURLToPath(new URL("../src/holostark/ui/", import.meta.url));
const html=readFileSync(ui+"index.html","utf8").replace("APP_HEADER",readFileSync(ui+"header.html","utf8"));
let current=0, tick, socket, now=1_000_000;
Date.now=()=>now;
class Element {
  constructor(id){
    this.id=id;this.value='';this.dataset={};this.options=[];
    this.classList={add(){},remove(){},toggle(){},contains:()=>false};
    this.lastChild={};this.nodes=new Map();this.hidden=false;
    this.textContent='';this.style={};this.children=[];
  }
  showModal(){this.open=true}
  close(){this.open=false;this.onclose?.()}
  add(option){this.options.push(option); if(this.options.length===1)this.value=option.value}
  querySelector(key){if(!this.nodes.has(key))this.nodes.set(key,new Element(key)); return this.nodes.get(key)}
  setAttribute(k,v){this[k]=v}
  removeAttribute(k){delete this[k]}
  append(...children){this.firstChild??=children[0];this.children.push(...children)}
  remove(){}
  replaceChildren(){this.firstChild=null;this.children=[]}
  click(){return this.onclick()}
}
class Socket {
  static OPEN=1;
  constructor(url){
    this.readyState=0;this.sent=[];socket=this;
    queueMicrotask(()=>{this.readyState=1;this.onopen();this.incoming({type:'ready'})})
  }
  send(raw){this.sent.push(JSON.parse(raw))}
  incoming(event){this.onmessage({data:JSON.stringify(event)})}
  close(){this.readyState=3;this.onclose()}
}
const preferences=new Map();
Object.defineProperty(globalThis,'navigator',{value:{},configurable:true});
let elements, fixtures;
const $=id=>{if(!elements.has(id))throw Error("Bad id "+id);return elements.get(id)};
Object.assign(globalThis,{
  matchMedia:()=>({matches:true}),requestAnimationFrame:()=>{},setInterval:cb=>tick=cb,
  document:{body:{dataset:{view:'voice'}},querySelector:()=>({content:'dummy'}),querySelectorAll:()=>[],
            getElementById:$,createElement:tag=>new Element(tag),createTextNode:()=>({appendData(){}})},
  window:{addEventListener(){}},location:{host:'test.invalid',hash:'#voice'},
  Option:class{constructor(text,value){this.text=text;this.value=value}},WebSocket:Socket,
  localStorage:{getItem:k=>preferences.get(k)??null,setItem:(k,v)=>preferences.set(k,v)},
  fetch:async()=>({ok:true,json:async()=>fixtures})
});
async function boot(overrides={}){
  fixtures={default_speech:'off',default_asr:'jarvis',activation:'name',wake_name:'Джарвис',profile:{ready:true,count:3},
            devices:{mic:{name:'stub'},loopback:{name:'speakers'}},shortcuts:{'включи экран':'screen'},
            providers:{text:{codex:'Codex'},speech:{tts:'Sample voice'},asr:{secondary:'Secondary',jarvis:'Jarvis'}},...overrides};
  elements=new Map([...html.matchAll(/id="([^"]+)"/g)].map(([,id])=>[id,new Element(id)]));
  await import(pathToFileURL(ui+'console.js').href+'?holo='+(++current));
  assert.equal($('linkState').textContent,'На связи');
}
test('Prism clamps the live signal and clears the meter when audio stops',t=>{
  const image=new Element('reactor'), samples=new Element('samples');
  const style=new Map();
  image.style={setProperty:style.set.bind(style),removeProperty:style.delete.bind(style)};
  const media={matches:true};
  t.mock.method(globalThis,'matchMedia',()=>media);
  let decay;
  t.mock.method(globalThis,'setTimeout',callback=>{decay=callback});
  const pulse=reactor(image,samples);
  pulse(1);
  assert.equal(style.size,0);
  media.matches=false;
  pulse(NaN);
  assert.equal(samples.d,undefined);
  pulse(2);
  assert.equal(style.get('--pulse'),'1.00');
  assert.match(samples.d,/v24$/);
  decay();
  assert.equal(style.size,0);
  assert.equal(samples.d,undefined);
});
test('switching languages preserves the live microphone, socket, draft and streamed reply',async()=>{
  await boot();
  const {setLanguage}=await import('../src/holostark/ui/i18n.js');
  const connection=socket;
  await listen();
  const sent=socket.sent.length;
  try {
    $('question').value='Мой текст';
    setLanguage('en');
    assert.equal($('name').textContent,'Listening');
    assert.equal($('linkState').textContent,'Connected');
    assert.equal($('mic-status').hidden,false);
    assert.equal($('listen').querySelector('span').textContent,'Turn off microphone');
    socket.incoming({type:'turn',text:'Исходный вопрос'});
    socket.incoming({type:'delta',text:'Ответ ',ms:30});
    setLanguage('ru');
    socket.incoming({type:'delta',text:'агента',ms:60});
    const [user,reply]=$('messages').children;
    assert.equal(user.textContent,'Исходный вопрос');
    assert.equal(reply.children[1].textContent,'Ответ агента');
    assert.equal($('question').value,'Мой текст');
    assert.equal($('linkState').textContent,'На связи');
    assert.equal($('mic-status').hidden,false);
    assert.equal(socket,connection);
    assert.equal(socket.sent.length,sent);
  } finally {setLanguage('ru');socket.close()}
});
test('voice turns dismiss overlays and keep the draft separate from streamed text',async()=>{
  await boot();
  $('question').value='my draft';
  for(const [button,dialog] of [['reactorButton','prismDetail'],['more','prompts']]){
    $(button).click();
    assert.equal($(dialog).open,true);
    socket.incoming({type:'turn',text:'Question'});
    assert.equal($(dialog).open,false);
    socket.incoming({type:'delta',text:'<tag>',ms:20});
    socket.incoming({type:'delta',text:' answer'});
    socket.incoming({type:'text_done'});
    socket.incoming({type:'done'});
    const [byline,body]=$('messages').children.at(-1).children;
    assert.equal(byline.className,'byline');
    assert.equal(body.textContent,'<tag> answer');
    assert.equal($('question').value,'my draft');
  }
});
test('answer formatting survives split markers and leaves user text literal',async()=>{
  await boot();
  const title='Поиск • 120 запросов';
  const note='Средняя задержка 12 мс | Максимум 24 мс';
  const text='**'+title+'<br><sup>'+note+'</sup>**';
  socket.incoming({type:'turn',text});
  const [user,reply]=$('messages').children;
  assert.equal(user.textContent,text);
  const body=reply.children[1];
  for(const char of text)socket.incoming({type:'delta',text:char,ms:20});
  function check(node){
    const [bold]=node.children;
    assert.equal(bold.id,'strong');
    const [heading,br,caption]=bold.children;
    assert.equal(heading,title);
    assert.equal(br.id,'br');
    assert.equal(caption.id,'small');
    assert.equal(caption.className,'answer-note');
    assert.deepEqual(caption.children,[note]);
  }
  check(body);
  socket.incoming({type:'text_done'});
  socket.incoming({type:'done'});
  check(body);
  check($('screenText'));
});
async function listen(seconds=null){
  await $('listen').click();
  assert.deepEqual(socket.sent.at(-1),{type:'mic',source:'windows'});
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
test('agent-only installs keep both composers usable without audio or stale provider choices',async t=>{
  const open=t.mock.fn();
  navigator.mediaDevices={getUserMedia:open};
  preferences.set('holostark.speech','tts');
  preferences.set('holostark.asr.v2','secondary');
  t.after(()=>{delete navigator.mediaDevices;preferences.clear()});
  const request=t.mock.method(globalThis,'fetch');
  const text={codex:'Codex'};
  for(const config of [{providers:{text,asr:{},speech:{}},profile:null,default_asr:null},{providers:{text}}]){
    await boot(config);
    for(const id of ['screenMic','listen','meters','profile','profileNav','sourceSetting','asrSetting','speechSetting','warm'])
      assert.equal($(id).hidden,true,id);
    assert.deepEqual(socket.sent,[{token:'dummy',harness:'codex',speech:'off'}]);
    assert.equal($('text').disabled,false);
    await $('warm').click();
    await $('listen').click();
    for(const [form,input] of [['compose','question'],['screenCompose','screenQuestion']]){
      $(input).value='Ask from '+form;
      await $(form).onsubmit({preventDefault(){}});
      assert.deepEqual(socket.sent.at(-1),{type:'ask',text:'Ask from '+form});
      socket.incoming({type:'turn',text:'Question'});
      socket.incoming({type:'delta',text:'Reply',ms:30});
      socket.incoming({type:'text_done'});
      socket.incoming({type:'done'});
      assert.equal($('messages').children.at(-1).children[1].textContent,'Reply');
      assert.equal($('warm').hidden,true);
    }
    socket.close();
  }
  assert.equal(open.mock.callCount(),0);
  assert.deepEqual(request.mock.calls.map(call=>call.arguments[0]),['/api/status','/api/status']);
});

test('recognition-only installs support enrollment and microphone input without playback',async t=>{
  const providers={text:{codex:'Codex'},asr:{secondary:'Secondary'},speech:{}};
  const assign=t.mock.fn();
  location.assign=assign;
  t.after(()=>delete location.assign);
  await boot({providers,microphone:true,profile:{ready:false,count:0}});
  for(const id of ['listen','meters','screenMic','profile','profileNav','sourceSetting','asrSetting'])
    assert.equal($(id).hidden,false,id);
  await $('listen').click();
  assert.equal(assign.mock.calls[0].arguments[0],'/profile');
  await boot({providers});
  assert.equal($('speechSetting').hidden,true);
  assert.equal($('warm').hidden,true);
  assert.deepEqual(socket.sent[0],{token:'dummy',harness:'codex',asr:'secondary',speech:'off'});
  await listen();
  result();
  socket.incoming({type:'turn',text:'Question'});
  socket.incoming({type:'delta',text:'Reply',ms:30});
  socket.incoming({type:'text_done'});
  assert.doesNotMatch($('timing').textContent,/Синтез речи/);
  socket.close();
});

test('speech-only installs offer warmup without advertising microphone input',async t=>{
  const providers={text:{codex:'Codex'},asr:{},speech:{tts:'Sample voice'}};
  await boot({providers,default_speech:'tts',default_asr:null,profile:null});
  assert.equal($('speechSetting').hidden,false);
  assert.equal($('warm').hidden,false);
  for(const id of ['screenMic','listen','profileNav','profile','meters','asrSetting','sourceSetting'])
    assert.equal($(id).hidden,true,id);
  assert.deepEqual(socket.sent[0],{token:'dummy',harness:'codex',speech:'tts'});
  const request=t.mock.method(globalThis,'fetch',async()=>({ok:true,json:async()=>({ms:4})}));
  t.mock.method(globalThis,'setTimeout',()=>{});
  await $('warm').click();
  assert.equal(request.mock.calls[0].arguments[0],'/api/warmup?speech=tts');
  assert.equal($('warm').hidden,true);
  socket.close();
});

test('only offer usable capture modes and never open the microphone on load',async t=>{
  const open=t.mock.fn();
  navigator.mediaDevices={getUserMedia:open};
  t.after(()=>delete navigator.mediaDevices);
  await boot({devices:null});
  assert.deepEqual($('source').options.map(o=>o.value),['browser']);
  assert.equal($('source').value,'browser');
  assert.equal($('source').hidden,true);
  assert.equal($('sourceName').textContent,'Браузер');
  assert.equal($('listen').disabled,false);
  await boot({devices:{mic:{name:'missing loopback'}}});
  assert.deepEqual($('source').options.map(o=>o.value),['browser']);
  await boot();
  assert.deepEqual($('source').options.map(o=>o.value),['windows','browser']);
  assert.equal($('source').hidden,false);
  assert.equal($('sourceName').hidden,true);
  await listen();
  assert.equal(open.mock.callCount(),0);
});
test('no capture API or disabled microphone keeps voice controls unavailable',async()=>{
  for(const config of [{devices:null},{profile:null}]) {
    await boot(config);
    assert.equal($('source').options.length,0);
    assert.equal($('listen').disabled,true);
    assert.equal($('screenMic').disabled,true);
  }
  await boot();
  assert.deepEqual($('source').options.map(o=>o.value),['windows']);
  assert.equal($('source').hidden,true);
  assert.equal($('sourceName').title,'stub');
});
test('a disabled microphone overrides an ASR catalog and a ready profile',async()=>{
  await boot({microphone:false});
  for(const id of ['screenMic','listen','meters','profile','profileNav','sourceSetting','asrSetting'])
    assert.equal($(id).hidden,true,id);
  assert.equal($('listen').disabled,true);
  assert.equal('asr' in socket.sent[0],false);
  assert.equal($('source').options.length,0);
  assert.doesNotMatch($('privacy').textContent,/микрофона/);
});
test('manual input works without enrollment and releases browser tracks on muted',async t=>{
  const track={stop:t.mock.fn()};
  const open=t.mock.fn(async()=>({getTracks:()=>[track],getAudioTracks:()=>[track]}));
  const close=t.mock.fn(async()=>{});
  navigator.mediaDevices={getUserMedia:open};
  globalThis.AudioContext=class {
    sampleRate=16000;
    async resume(){}
    createScriptProcessor(){return {connect(){}}}
    createMediaStreamSource(){return {connect(){}}}
    close=close;
  };
  t.after(()=>{delete navigator.mediaDevices;delete globalThis.AudioContext});
  await boot({microphone:true,profile:null,activation:'manual',wake_name:null,devices:null});
  assert.equal(open.mock.callCount(),0);
  assert.equal(socket.sent[0].asr,'jarvis');
  for(const id of ['listen','meters','screenMic','sourceSetting','asrSetting'])
    assert.equal($(id).hidden,false,id);
  for(const id of ['profile','profileNav','similarity'])assert.equal($(id).hidden,true,id);
  assert.match($('privacy').textContent,/голосовым сервисам/);
  assert.match($('guide').textContent,/одну фразу/);
  await $('listen').click();
  assert.equal(open.mock.callCount(),1);
  assert.deepEqual(socket.sent.at(-1),{type:'mic',source:'browser'});
  socket.incoming({type:'listening',seconds:null});
  assert.doesNotMatch($('privacy').textContent,/до ручного отключения/);
  socket.incoming({type:'follow_up',seconds:120});
  assert.equal($('mic-mode').textContent,'Слушаю одну фразу');
  socket.incoming({type:'notice',message:'test'});
  socket.incoming({type:'result',matched:false,manual:true,text:'test'});
  assert.equal($('notice').hidden,false);
  socket.incoming({type:'result',matched:null,manual:true,text:'test'});
  assert.equal($('notice').hidden,true);
  socket.incoming({type:'muted'});
  assert.equal($('mic-status').hidden,true);
  assert.equal(track.stop.mock.callCount(),1);
  assert.equal(close.mock.callCount(),1);
  socket.close();
  assert.equal(track.stop.mock.callCount(),1);
});
test('wake labels are literal, localized, and optional on servers without a profile',async()=>{
  const {setLanguage}=await import('../src/holostark/ui/i18n.js');
  const word='<b>Альфа</b>';
  await boot({microphone:true,profile:null,activation:'wake',wake_name:word});
  assert.equal($('guide').textContent,`Начните фразу со слова «${word}»`);
  await $('listen').click();
  socket.incoming({type:'listening'});
  assert.equal($('mic-mode').textContent,`Жду «${word}»`);
  try {
    setLanguage('en',false);
    assert.equal($('mic-mode').textContent,`Waiting for “${word}”`);
    assert.match($('privacy').textContent,/Configured voice services/);
  } finally {setLanguage('ru',false)}
  socket.incoming({type:'result',wake:false,text:'skip'});
  assert.doesNotMatch($('notice').textContent,/Голос узнал/);
  socket.incoming({type:'result',wake:true,text:word,follow_up_seconds:180});
  active();
  socket.close();
  await boot({activation:undefined,wake_name:undefined});
  assert.equal($('guide').textContent,'Начните фразу со слова активации');
  await $('listen').click();
  socket.incoming({type:'listening'});
  assert.equal($('mic-mode').textContent,'Жду слово активации');
});
test('a configured server-side wake detector does not prevent connecting',async()=>{
  await boot({default_speech:'tts',providers:{
    text:{codex:'Codex'},speech:{tts:'Sample voice'},asr:{jarvis:'Jarvis'},wake:{'http':'HTTP'}
  }});
  assert.equal(socket.sent[0].asr,'jarvis');
  assert.equal(socket.sent[0].speech,'tts');
  assert.equal(socket.sent[0].wake,undefined);
});
test('ASR migration and explicit choice require confirmation',async()=>{
  preferences.set('holostark.asr','secondary');await boot();assert.equal(socket.sent[0].asr,'jarvis');
  $('asr').value='secondary';$('asr').onchange();socket.incoming({type:'provider',message:'rejected'});
  assert.equal($('asr').value,'jarvis');
  $('asr').value='secondary';$('asr').onchange();socket.incoming({type:'provider',kind:'asr',key:'secondary'});
  await boot();assert.equal(socket.sent[0].asr,'secondary');
  preferences.clear();await boot({default_asr:'missing'});assert.equal(socket.sent[0].asr,'secondary');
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
  await boot({default_speech:'tts'});await listen();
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
test('a configured multiword shortcut preserves a streaming reply and typed persona commands',async t=>{
  const pushState=t.mock.fn();
  globalThis.history={pushState};
  t.after(()=>delete globalThis.history);
  for(const name of ['Окей Луна','你好 Lúna']){
    await boot({wake_name:name,shortcuts:{'покажи экран':'screen'}});
    await $('listen').click();
    socket.incoming({type:'listening'});
    socket.incoming({type:'turn',text:'Question'});
    socket.incoming({type:'delta',text:'Partial ',ms:30});
    result({text:name.toUpperCase()+', пожалуйста, покажи экран'});
    socket.incoming({type:'navigate',view:'screen'});
    socket.incoming({type:'delta',text:'reply',ms:60});
    assert.equal($('messages').children.at(-1).children[1].textContent,'Partial reply');
    const sent=socket.sent.length;
    $('question').value='Jarvis, покажи экран';
    await $('compose').onsubmit({preventDefault(){}});
    assert.equal(socket.sent.length,sent);
    socket.close();
  }
  assert.equal(pushState.mock.callCount(),4);
});
test('stop holds both microphone buttons until muted or socket disconnect',async()=>{
  await boot({activation:'manual',wake_name:null,profile:null,microphone:true});
  await $('listen').click();
  socket.incoming({type:'listening'});
  await $('listen').click();
  assert.equal($('listen').disabled,true);
  assert.equal($('screenMic').disabled,true);
  await $('listen').click();
  assert.deepEqual(socket.sent.slice(1),[{type:'mic',source:'windows'},{type:'mute'}]);
  socket.incoming({type:'muted'});
  assert.equal($('listen').disabled,false);
  await $('listen').click();
  socket.incoming({type:'listening'});
  assert.equal($('mic-status').hidden,false);
  await $('listen').click();
  const old=socket;
  old.close();
  await $('listen').click();
  assert.notEqual(socket,old);
  socket.incoming({type:'listening'});
  old.incoming({type:'muted'});
  assert.equal($('mic-status').hidden,false);
  socket.close();
});
test('cancel/reset/mute/disconnect clear session, late done ignored',async()=>{
  await boot();await listen();result();active();socket.incoming({type:'turn',text:'x'});
  $('interrupt').click();waiting();socket.incoming({type:'done',follow_up_seconds:180});waiting();
  result();active();$('clear').click();waiting();
  result();active();await $('listen').click();assert.equal($('mic-status').hidden,true);
  assert.doesNotMatch($('privacy').textContent,/до ручного отключения/);
  socket.incoming({type:'muted'});
  await listen();waiting();result();active();socket.close();assert.equal($('mic-status').hidden,true);
  await listen();waiting();
});
test('legacy finite mic limit and ASR defaults survive disabled storage',async t=>{
  for(const key of ['getItem','setItem'])t.mock.method(localStorage,key,()=>{throw Error('disabled')});
  await boot();assert.equal(socket.sent[0].asr,'jarvis');await listen(120);
  assert.equal($('mic-timer').textContent,'02:00');time(61);assert.equal($('mic-timer').textContent,'00:59');
  socket.incoming({type:'muted'});assert.equal($('mic-status').hidden,true)
});
test('confirmed capabilities and tool activity follow the connected harness',async()=>{
  await boot();
  assert.doesNotMatch($('privacy').textContent,/Веб-поиск включён/);
  socket.incoming({type:'ready',capabilities:{web_search:'live',read_board:true}});
  assert.match($('privacy').textContent,/Веб-поиск включён.*Статусы проектов доступны для чтения/);
  socket.incoming({type:'turn',text:'Найди информацию'});
  socket.incoming({type:'activity',stage:'tool_started',tool:'web'});
  assert.equal($('timing').textContent,'Ищу в интернете…');
  socket.incoming({type:'activity',stage:'tool_started',tool:'board'});
  assert.equal($('timing').textContent,'Читаю доску…');
  socket.close();
  assert.doesNotMatch($('privacy').textContent,/Веб-поиск включён/);
});


test('direct board entry leaves dialogue disconnected until the user returns to the assistant',async t=>{
  let route;
  t.mock.method(window,'addEventListener',(name,fn)=>{if(name==='hashchange')route=fn});
  t.after(()=>{location.hash='#voice'});
  const previous=socket;
  location.hash='#board?tab=agents';
  fixtures={default_speech:'off',profile:null,devices:{},shortcuts:{},providers:{text:{codex:'Codex'},speech:{},asr:{}}};
  elements=new Map([...html.matchAll(/id="([^"]+)"/g)].map(([,id])=>[id,new Element(id)]));
  await import(pathToFileURL(ui+'console.js').href+'?holo='+(++current));
  assert.equal(socket,previous);
  assert.equal($('workspaceView').hidden,false);
  assert.equal($('display').hidden,true);
  assert.match($('workspaceState').textContent,/Источник проектов/);
  location.hash='#voice';
  route();
  await Promise.resolve();
  assert.notEqual(socket,previous);
  assert.equal($('linkState').textContent,'На связи');
});

test('entering the board mutes capture and stops current and late playback',async t=>{
  const played=[];
  let route;
  t.mock.method(window,'addEventListener',(name,fn)=>{if(name==='hashchange')route=fn});
  t.after(()=>{delete globalThis.AudioContext;location.hash='#voice'});
  globalThis.AudioContext=class {
    state='running';currentTime=0;
    createGain(){return {connect(){},gain:{setTargetAtTime(){}}}}
    createBuffer(){return {duration:1,getChannelData:()=>new Float32Array(2)}}
    createBufferSource(){return {connect(){},disconnect(){},start(){played.push(this)},stop(){this.stopped=true}}}
  };
  await boot({default_speech:'tts'});
  await listen();
  const audio=()=>{
    socket.incoming({type:'audio',rate:24000,ms:100});
    socket.onmessage({data:new Int16Array([100,200]).buffer});
  };
  socket.incoming({type:'turn',text:'Question'});
  audio();
  assert.equal(played.length,1);
  location.hash='#board';
  route();
  assert.equal(played[0].stopped,true);
  assert.equal(socket.sent.at(-1).type,'mute');
  audio();
  assert.equal(played.length,1);
  assert.equal($('workspaceView').hidden,false);
  assert.equal($('display').hidden,true);
});

test('a failed speech connection falls back to text without replacing the saved preference',async t=>{
  preferences.set('holostark.speech','tts');
  t.after(()=>preferences.clear());
  await boot({default_speech:'tts'});
  socket.incoming({type:'ready',speech:'off',message:'Speech unavailable'});
  assert.equal($('speech').value,'off');
  assert.equal($('speech').dataset.selected,'off');
  assert.equal($('notice').textContent,'Speech unavailable');
  assert.equal(preferences.get('holostark.speech'),'tts');
  assert.equal($('warm').hidden,true);
  socket.close();
});

test('voice profile shows the selected recognizer and sends that ID for enrollment and testing',async t=>{
  const dir=new URL('../src/holostark/asr/live_ui/',import.meta.url);
  const page=readFileSync(new URL('index.html',dir),'utf8').replace('APP_HEADER',readFileSync(ui+'header.html','utf8'));
  // The server mounts the profile and console modules together under /assets.
  const source=readFileSync(new URL('live.js',dir),'utf8').replaceAll('from "./','from "'+pathToFileURL(ui).href);
  globalThis.ResizeObserver=class {observe(){}};
  globalThis.getComputedStyle=()=>({getPropertyValue(){}});
  t.after(()=>{delete globalThis.ResizeObserver;delete globalThis.getComputedStyle;preferences.clear()});
  for(const [saved,expected,mode] of [['alt','alt','enroll'],['missing','main','listen']]){
    preferences.set('holostark.asr.v2',saved);
    fixtures={microphone:true,profile:{ready:mode==='listen',required:1,count:0,limit:4,threshold:.8},
      devices:{mic:{name:'mock'},loopback:{}},phrases:['test'],limits:{listen:30,enroll:30},
      providers:{asr:{alt:'Alternate',main:'Primary'}},default_asr:'main'};
    elements=new Map([...page.matchAll(/id="([^"]+)"/g)].map(([,id])=>[id,new Element(id)]));
    $('wave').getContext=()=>({fillRect(){}});
    await import('data:text/javascript,'+encodeURIComponent(source)+'#'+mode);
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal($('asrSetting').hidden,false);
    assert.equal($('asr').value,expected);
    assert.equal($('asr').disabled,false);
    if(mode==='listen')$('asr').value='alt';
    await $('start').click();
    assert.equal($('asr').disabled,true);
    assert.deepEqual(socket.sent,[{token:'dummy',mode,source:'windows',asr:'alt'}]);
    socket.readyState=3;
    socket.incoming({type:'end'});
    assert.equal($('asr').disabled,false);
  }
});
