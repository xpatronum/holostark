import {reactor} from "./reactor.js";
import {setupComparison} from "./comparison.js";
import {capture} from "./capture.js";
import {HoloStar} from "./display.js";

const $=id=>document.getElementById(id);
const token=document.querySelector("meta[name=voice-token]").content;
const pulse=reactor($("reactor"));
let info, ws, mic, response, warming=false, pending=false, replying=false, rejecting=false, first;
let switching, stopping=false, capabilities={};
let autoWarm, warmTimer;
function trackWarmup(socket,state){
  if(socket!==ws)return;
  clearTimeout(warmTimer);
  autoWarm=state;
  update();
  if(state==="warming"||state==="ready"){
    warmTimer=setTimeout(async()=>{
      try{
        const r=await fetch("/api/status");
        trackWarmup(socket,r.ok?(await r.json()).voice_warmup:"idle");
      }catch{trackWarmup(socket,"idle")}
    },state==="warming"?1200:540000);
  }
}
const settings=["source","asr","text","speech"];
const send=data=>ws.send(JSON.stringify(data));
const seconds=ms=>(ms/1000).toFixed(2).replace(".",",")+" с";

// Store only provider choices confirmed by the server.
class ProviderSelection {
  constructor(select,key) {
    this.select=select;
    this.key=key;
  }
  restore(fallback) {
    let saved;
    try {saved=localStorage.getItem(this.key)} catch {}
    const choices=new Set([...this.select.options].map(option=>option.value));
    if(choices.has(saved))this.select.value=saved;
    else if(choices.has(fallback))this.select.value=fallback;
  }
  remember(value) {
    try {localStorage.setItem(this.key,value)} catch {}
  }
}
const speechSelection=new ProviderSelection($("speech"),"holostark.speech");
// The old GigaAM default was not an explicit choice of wake mode.
const asrSelection=new ProviderSelection($("asr"),"holostark.asr.v2");

const wakeSelection=new ProviderSelection($("wake"),"holostark.wake");
const hasMicrophone=()=>info?.microphone??!!info?.profile;
const canListen=()=>hasMicrophone()&&(info.speaker_verification===false||info.profile?.ready);
let micId=0;
class MicrophoneSession {
  id=++micId;
  abort=new AbortController();
  ready=false;
  dialogueUntil=0;
  start(seconds) {
    this.ready=true;
    this.listenUntil=Number.isFinite(seconds)?Date.now()+seconds*1000:null;
  }
  // This clock only displays the window granted by the server.
  followUp(seconds) {
    if(!this.ready||!Number.isFinite(seconds))return;
    this.dialogueUntil=seconds>0?Date.now()+seconds*1000:0;
  }
  render() {
    const now=Date.now(), active=this.dialogueUntil>now;
    const until=active?this.dialogueUntil:this.listenUntil;
    const mode=$("mic-mode"), timer=$("mic-timer");
    const label=active?"Можно без имени":replying||player.sources.size?"Скажите «Стоп», чтобы прервать":"Жду «Джарвис»";
    if(mode.textContent!==label)mode.textContent=label;
    timer.hidden=until===null;
    if(timer.hidden)return;
    const left=Math.max(0,Math.ceil((until-now)/1000));
    timer.setAttribute("aria-label",active?"До следующего обращения по имени":"До выключения микрофона");
    timer.textContent=[Math.floor(left/60),left%60].map(n=>String(n).padStart(2,"0")).join(":");
  }
}

class Player {
  constructor() {this.sources=new Set();this.next=0}
  async unlock() {
    if($("speech").value==="off")return;
    if(!this.ctx)this.ctx=new AudioContext();
    if(this.ctx.state!=="running")await this.ctx.resume();
  }
  play(bytes) {
    if(!this.ctx || !this.rate || !bytes.byteLength)return;
    const raw=new Int16Array(bytes),buffer=this.ctx.createBuffer(1,raw.length,this.rate);
    const samples=buffer.getChannelData(0);
    let sum=0;
    for(let i=0;i<raw.length;i++){
      samples[i]=raw[i]/32768;
      sum+=samples[i]*samples[i];
    }
    const node=this.ctx.createBufferSource();
    node.buffer=buffer;
    node.connect(this.ctx.destination);
    node.onended=()=>{this.sources.delete(node);confirmPlayback();update()};
    this.sources.add(node);
    const now=this.ctx.currentTime;
    this.next=Math.max(this.next, now+(this.next<=now ? .105 : 0));
    node.start(this.next);
    this.next+=buffer.duration;
    pulse(Math.sqrt(sum/raw.length)*8);
    update();
  }
  stop(){
    for(const node of this.sources){node.onended=null;node.stop();node.disconnect()}
    this.sources.clear();this.rate=0;this.next=0;
  }
}
const player=new Player();
let playbackId=null;
function confirmPlayback(){
  if(!playbackId||replying||player.sources.size||ws?.readyState!==WebSocket.OPEN)return;
  send({type:"played",playback_id:playbackId});
  playbackId=null;
}
const display=document.body.dataset.view==="off" ? null : new HoloStar($);

function notice(message="") {
  $("notice").textContent=message;
  $("notice").hidden=!message;
}
function remoteStop(status){
  const line=$("remote-stop");
  stopping=status==="checking";
  line.textContent=({
    checking:"Запрошена остановка агента…",
    unconfirmed:"Остановка агента не подтверждена. Проверьте запуск у провайдера.",
    cancelled:"Агент остановлен.",interrupted:"Работа агента прервана.",
    completed:"Агент уже завершил работу.",failed:"Агент завершил работу с ошибкой."
  })[status]||"";
  line.classList.toggle("confirmed",status!=="unconfirmed");
  line.hidden=!line.textContent;
}
function update() {
  const playing=player.sources.size>0, busy=replying||playing||pending;
  const connected=ws?.readyState===WebSocket.OPEN;
  $("linkDot").classList.toggle("on",connected);
  $("linkState").textContent=connected?"На связи":ws?"Подключение":"Нет связи";
  $("name").textContent=playing?"Говорю":pending||replying?"Думаю…":
    mic?(mic.ready?"Слушаю":"Подключаю микрофон…"):"Готов к работе";
  $("guide").hidden=!!mic?.ready;
  $("mic-status").hidden=!mic?.ready;
  if(mic?.ready)mic.render();
  else $("guide").textContent=playing?"Можно прервать ответ":busy?"Готовлю ответ":
    !hasMicrophone()?"Доступен ввод с клавиатуры":!canListen()?
    "Для голосового ввода запишите три фразы в профиле":"Начните фразу со слова «Джарвис»";
  $("listen").classList.toggle("recording",!!mic);
  $("listen").querySelector("span").textContent=mic?"Выключить микрофон":
    !hasMicrophone()?"Микрофон недоступен":canListen()?"Включить микрофон":"Настроить микрофон";
  $("listen").querySelector("use").setAttribute("href",mic?"#stop":"#mic");
  $("listen").disabled=!mic&&(!hasMicrophone()||pending||!!switching);
  $("wake").disabled=!!mic||busy||stopping||!!switching;
  $("compare").disabled=busy||stopping||!!switching;
  $("warm").hidden=busy||$("speech").value==="off"||!!$("timing").textContent;
  const localWarm=$("speech").value==="drama3"?autoWarm:null;
  $("warm").disabled=warming||localWarm==="warming";
  $("warm").lastChild.textContent=$("warm").disabled?"Идёт прогрев…":
    localWarm==="ready"?"Голос прогрет":"Прогреть голос";
  $("interrupt").hidden=!busy;
  $("compose").querySelector("button").disabled=!info||!$("question").value.trim()||pending||!!switching;
  for(const key of settings)$(key).disabled=!!mic||busy||!!switching||stopping||
    (!hasMicrophone()&&["source","asr"].includes(key));
  $("clear").disabled=!info;
  $("privacy").textContent=$("text").value==="codex"?
    "Codex получает текст и контекст."+
    (capabilities.web_search==="live"?" Веб-поиск включён.":capabilities.web_search==="cached"?" Поиск по индексу.":"")+
    (capabilities.read_board?" Доска доступна для чтения.":"")+" Команды Mac и ПК отключены.":
    $("text").value==="hermes"?
    "Hermes получает текст и контекст. Профиль шлюза может хранить историю и запускать инструменты.":
    $("text").value==="direct"?
    "Запрос и контекст идут напрямую на настроенный сервер модели. Инструменты отключены.":
    "Текст и контекст отправляются выбранному провайдеру.";
  if(info?.speaker_verification===false&&hasMicrophone())$("privacy").textContent+=" Доступен любой голос.";
  if(mic?.ready&&mic.listenUntil===null)$("privacy").textContent+=" Микрофон работает до ручного отключения.";
}
function scroll(){ $("thread").scrollTop=$("thread").scrollHeight }
function bubble(role,text) {
  $("intro").hidden=true;
  const row=document.createElement("div");
  row.className="msg "+role;
  row.textContent=text;
  $("messages").append(row);
  while($("messages").childElementCount>60)$("messages").firstChild.remove();
  scroll(); return row;
}
function stopReply(){
  playbackId=null;player.stop();replying=pending=false;
  response?.classList.remove("streaming");
  if(response&&!response.textContent)response.remove();
  response=null;update();
}
function interrupt(){
  if(replying&&$("text").value==="hermes"&&response?.classList.contains("streaming"))remoteStop("checking");
  rejecting=true; stopReply();
}
function cancel(){
  mic?.followUp(0);
  interrupt();
  if(ws?.readyState===WebSocket.OPEN)send({type:"cancel"});
}
function micOff(){
  const session=mic;mic=null;
  clearTimeout(session?.retry);
  clearTimeout(session?.stable);
  session?.abort.abort();
  $("level").textContent="ВХОД  — дБ";update();
}
function mute(){
  if(mic?.sent&&ws?.readyState===1)send({type:"mute",mic_id:mic.id});
  micOff();
}
function recoverMic(session,reason){
  if(session!==mic||session.retry)return;
  const delay=[1,2,4,8,16][session.attempt];
  mute();
  if(!delay||!canListen()||$("wake-dialog").open){
    notice(reason+" Микрофон выключен. Включите его вручную.");
    return;
  }
  const waiting=mic=new MicrophoneSession();
  waiting.retry=setTimeout(()=>{
    if(mic!==waiting)return;
    if($("wake-dialog").open)micOff();
    else startMic(session.attempt+1);
  },delay*1000);
  notice(reason+" Повтор через "+delay+" с.");
  update();
}
function handle(e){
  if(e.mic_id!=null&&e.mic_id!==mic?.id)return;
  if(e.remote_status)remoteStop(e.remote_status);
  else if(stopping&&["turn","cancelled","error"].includes(e.type))remoteStop();
  if(e.type==="turn"){
    rejecting=false;stopReply();notice();replying=true;first=null;
    $("timing").textContent="Жду ответ…";update();
    bubble("user",e.text);response=bubble("assistant streaming","");
  } else if(e.type==="interrupt"){interrupt()}
  else if(e.type==="cancelled"){mic?.followUp(e.follow_up_seconds??0);rejecting=false;stopReply();$("timing").textContent=""}
  else if(e.type==="error"){stopReply();notice(e.message);$("timing").textContent=""}
  else if(e.type==="notice"){
    if(mic)mic.failure=e.message;
    if(e.reset_follow_up)mic?.followUp(0);
    notice(e.message);
  }
  else if(e.type==="provider"){
    if(e.message&&switching)$(switching.key).value=switching.previous;
    if(e.kind)$(e.kind).dataset.selected=e.key;
    if(e.kind==="speech")speechSelection.remember(e.key);
    if(e.kind==="asr")asrSelection.remember(e.key);
    switching=null;notice(e.message);
  }
  else if(e.type==="muted"&&mic){
    mic.sent=false;
    if(e.retryable)recoverMic(mic,mic.failure||"Поток микрофона прерван.");
    else micOff();
  }
  else if(e.type==="listening"&&mic){
    const session=mic;
    session.start(e.seconds);
    if(session.attempt){
      session.stable=setTimeout(()=>{session.attempt=0},30000);
      notice();
    }
  }
  else if(e.type==="follow_up")mic?.followUp(e.seconds);
  else if(e.type==="meter" && mic){
    pulse((e.db+65)/50);
    $("level").textContent="ВХОД  "+Math.round(e.db)+" дБ";
    return;
  } else if(e.type==="result"){
    if(!mic?.ready||(info.speaker_verification!==false&&!e.matched))return;
    if(info.speaker_verification!==false)$("similarity").textContent="СХОДСТВО  "+(e.score==null?"—":e.score.toFixed(3));
    if(e.wake||e.follow_up){
      mic.followUp(e.follow_up_seconds);
      if(!display?.shortcut(e.text||""))interrupt();
      notice();
    }else if(info.speaker_verification!==false&&!replying&&!pending&&!player.sources.size){
      notice(mic.dialogueUntil>Date.now()?"Не разобрал фразу. Повторите, пожалуйста.":
        "Голос узнал. Не разобрал обращение «Джарвис».");
    }
  } else if(!rejecting && replying){
    if(e.type==="activity"){
      const tool=e.tool==="web"?"Ищу в интернете…":e.tool==="board"?"Читаю доску…":"Запущен инструмент…";
      $("timing").textContent=({
        tool_started:tool,tool_completed:"Инструмент завершил работу",
        subagent_started:"Запущен субагент…",approval_required:"Запрошено разрешение"
      })[e.stage]||"Жду ответ…";
    } else if(e.type==="delta"){
      if(first===null){first=e.ms;$("timing").textContent="Текст · "+seconds(first)}
      const bottom=$("thread").scrollHeight-$("thread").clientHeight-$("thread").scrollTop<70;
      response.textContent+=e.text;
      if(bottom)scroll();
    } else if(e.type==="text_done"){
      response.classList.remove("streaming");
      if(display){
        const bottom=$("thread").scrollHeight-$("thread").clientHeight-$("thread").scrollTop<70;
        display.attach(response);
        if(bottom)scroll();
      }
      if(!player.rate&&$("notice").hidden&&$("speech").value!=="off")$("timing").textContent+="   /   Синтез речи…";
    } else if(e.type==="audio"){
      player.rate=e.rate;
      if(!e.cue)$("timing").textContent="Текст · "+seconds(first)+"   /   Звук · "+seconds(e.ms);
    } else if(e.type==="speech_error"){
      player.stop();notice(e.message);$("timing").textContent="Текст · "+seconds(first);
    } else if(e.type==="done"){
      mic?.followUp(e.follow_up_seconds);
      replying=false;response=null;
      if(e.playback_id){playbackId=e.playback_id;confirmPlayback()}
    }
  }
  update();
}
let ready;
function connect() {
  if(ws && ws.readyState<2)return ready;
  if(mic?.ready)micOff();
  const socket=ws=new WebSocket("ws://"+location.host+"/dialogue");
  socket.binaryType="arraybuffer";
  update();
  ready=new Promise((resolve,reject)=>{
    socket.onopen=()=>{
      for(const key of ["speech","asr"])$(key).dataset.selected=$(key).value;
      socket.send(JSON.stringify({token,playback_ack:true,harness:$("text").value,
        speech:$("speech").value,asr:$("asr").value}));
    };
    socket.onmessage=({data})=>{
      if(socket!==ws)return;
      if(typeof data!=="string"){if(!rejecting&&replying)player.play(data);return}
      const event=JSON.parse(data);
      if(event.type==="ready"){
        capabilities=event.capabilities||{};resolve();trackWarmup(socket,event.warmup);return
      }
      if(event.type==="navigate"){
        pending=false;
        if(event.view==="backlog")interrupt();
      }
      if(!rejecting||["turn","navigate","cancelled","error"].includes(event.type))display?.handle(event);
      handle(event);
    };
    socket.onclose=()=>{
      reject(Error("Нет соединения с HoloStark."));
      if(socket!==ws)return;
      if(stopping)remoteStop("unconfirmed");
      switching=null;capabilities={};
      ws=null;micOff();stopReply();notice("Соединение прервано. Повторите запрос или обновите страницу.");
      display?.reset();
    };
  });
  return ready;
}
function disconnect() {
  const socket=ws;ws=null;capabilities={};
  socket?.close();micOff();stopReply();
}
async function ask(text) {
  if(!text.trim()||pending||!info||switching)return;
  if(replying||player.sources.size)interrupt();
  pending=true;update();notice();
  try {
    await Promise.all([player.unlock(),connect()]);
    if(!pending)return;
    mic?.followUp(0);
    send({type:"ask",text});
    $("question").value="";$("question").style.height="";
  } catch(e){pending=false;notice(e.message);update()}
}
$("compose").onsubmit=e=>{
  e.preventDefault();
  const input=$("question"), view=display?.shortcut(input.value);
  if(!view||view==="backlog")return ask(input.value);
  display.handle({type:"navigate",view});
  input.value="";input.style.height="";update();
};
$("question").onkeydown=e=>{
  if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();$("compose").requestSubmit()}
};
$("question").oninput=e=>{
  e.target.style.height="auto";e.target.style.height=e.target.scrollHeight+"px";update();
};
for(const b of document.querySelectorAll(".ideas button")) b.onclick=()=>ask(b.textContent);
$("interrupt").onclick=cancel;
$("defer").onclick=()=>{
  if(ws?.readyState===WebSocket.OPEN&&display?.backlog)send({type:"ask",text:"В бэклог"});
};
$("warm").onclick=async()=>{
  warming=true;notice();update();
  try{
    const voice=$("speech").value;
    const r=await fetch("/api/warmup?speech="+encodeURIComponent(voice),{method:"POST",headers:{"X-Voice-Token":token}});
    const result=await r.json();
    if(!r.ok)throw Error(result.error||"Ошибка прогрева.");
    if(!replying&&!pending&&$("speech").value===voice){
      $("timing").textContent="Голос готов · "+seconds(result.ms);
      setTimeout(()=>{if($("timing").textContent.startsWith("Голос готов")){
        $("timing").textContent=""; update();
      }},600000);
    }
  }catch(e){notice(e.message)}
  finally{warming=false;update()}
};
$("clear").onclick=()=>{
  mic?.followUp(0);
  interrupt();
  if(ws?.readyState===1)send({type:"reset"});
  $("messages").replaceChildren();$("intro").hidden=false;
  $("timing").textContent="";notice();update();
  display?.reset();
};
$("listen").onclick=()=>{
  if(mic){mute();return}
  if(!canListen()){location.assign("/profile");return}
  return startMic(0);
};
async function startMic(attempt){
  const session=mic=new MicrophoneSession();
  session.attempt=attempt;
  if(!attempt)notice();
  update();
  try {
    await Promise.all([attempt?null:player.unlock(),connect()]);
    if(session!==mic)return;
    const source=$("source").value;
    if(source==="browser"){
      await capture(data=>{
        if(mic!==session||!session.ready||ws?.readyState!==1)return;
        if(ws.bufferedAmount>64000){recoverMic(session,"Микрофон перегружен.");return}
        ws.send(data);
      },()=>recoverMic(session,"Потерян сигнал микрофона."),session.abort.signal);
      if(session!==mic)return;
    }
    send({type:"mic",source,mic_id:session.id,wake:$("wake").value||undefined});
    session.sent=true;
  } catch(e) {
    if(session!==mic)return;
    if(e.name==="NotReadableError"||e.name==="AbortError"){
      recoverMic(session,"Не удалось открыть микрофон.");return;
    }
    micOff();notice(e.name==="NotAllowedError"?"Разрешите доступ к микрофону браузера.":e.message);
  }
}
for (const key of settings) $(key).onchange=()=>{
  if(key==="text"){
    $("clear").click();disconnect();
    notice("Провайдер изменён. Начат новый диалог.");
    connect().catch(()=>{});
  }else if(key==="speech"||key==="asr"){
    if(ws?.readyState===WebSocket.OPEN){
      switching={key,previous:$(key).dataset.selected};
      send({type:"provider",kind:key,key:$(key).value});
    }
    $("timing").textContent="";update();
  }
};
function clock(){
  $("clock").textContent=new Date().toLocaleTimeString("ru-RU");
  if(mic?.ready)mic.render();
}
window.addEventListener("pagehide",disconnect);
clock();setInterval(clock,1000);
try {
  const r=await fetch("/api/status"); if(!r.ok)throw Error();
  info=await r.json();
  if(display){
    display.shortcuts=new Map(Object.entries(info.shortcuts));
    if(info.board)display.enableWorkspace(token,info.backlog);
  }
  const wakes=Object.entries(info.wake_detectors||{});
  if(info.speaker_verification===false){
    $("profileNav").hidden=$("profile").hidden=true;
    $("signature").textContent="";
    $("similarity").textContent=hasMicrophone()?"ЛЮБОЙ ГОЛОС":"";
  }
  if(hasMicrophone()&&wakes.length){
    $("signature").hidden=true;
    $("wake-picker").hidden=false;
    for(const [id,label] of wakes)$("wake").add(new Option(label,id));
    wakeSelection.restore(info.default_wake);
    $("wake").onchange=()=>wakeSelection.remember($("wake").value);
    $("compare").hidden=wakes.length<2;
    if(wakes.length>=2)setupComparison($,token,info.wake_detectors,()=>!!mic,mute);
  }
  for(const kind of ["text","speech","asr"])
    for(const [id,label] of Object.entries(info.providers[kind]||{}))$(kind).add(new Option(label,id));
  $("speech").add(new Option("Без озвучки","off"));
  if(!info.devices){$("source").value="browser";$("source").options[0].disabled=true}
  else $("source").title=info.devices.mic.name;
  $("profile").textContent=!info.profile?"Микрофон не настроен":info.profile.ready?
    "Профиль голоса · Образцов "+info.profile.count+" ↗":"Настроить голос ↗";
  speechSelection.restore(info.default_speech);
  asrSelection.restore(info.default_asr);
  update();await connect();
} catch {notice("Нет соединения с HoloStark. Обновите страницу.")}
