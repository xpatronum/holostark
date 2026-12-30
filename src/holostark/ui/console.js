import {reactor} from "./reactor.js";
import {capture, configureSources} from "./capture.js";
import {HoloStar} from "./display.js";

const $=id=>document.getElementById(id);
const token=document.querySelector("meta[name=voice-token]").content;
const pulse=reactor($("reactor"),$("samples"));
let info, ws, mic, response, warming=false, pending=false, replying=false, rejecting=false, first;
let switching, stopping=false, capabilities={};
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

class MicrophoneSession {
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
    const label=active?"Можно без имени":"Жду «Джарвис»";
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
    node.onended=()=>{this.sources.delete(node);update()};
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
const display=document.body.dataset.view==="off" ? null : new HoloStar($);

function notice(message="") {
  $("notice").textContent=message;
  $("notice").hidden=!message;
  $("screenInfo").textContent=message||$("name").textContent;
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
  const hasMic=!!$("source").value;
  const connected=ws?.readyState===WebSocket.OPEN;
  $("linkDot").classList.toggle("on",connected);
  $("linkState").textContent=connected?"На связи":ws?"Подключение":"Нет связи";
  $("hud").dataset.state=playing?"speaking":busy?"thinking":mic?.ready?"listening":"idle";
  $("name").textContent=playing?"Говорю":pending||replying?"Думаю…":
    mic?(mic.ready?"Слушаю":"Подключаю микрофон…"):"Готов к работе";
  $("guide").hidden=!!mic?.ready;
  $("mic-status").hidden=!mic?.ready;
  if(mic?.ready)mic.render();
  else $("guide").textContent=playing?"Можно прервать ответ":busy?"Готовлю ответ":
    !hasMic?"Доступен ввод с клавиатуры":!info.profile.ready?
    "Для голосового ввода запишите три фразы в профиле":"Начните фразу со слова «Джарвис»";
  $("listen").classList.toggle("recording",!!mic);
  $("listen").querySelector("span").textContent=mic?"Выключить микрофон":
    !hasMic?"Микрофон недоступен":info.profile.ready?"Включить микрофон":"Настроить микрофон";
  $("listen").querySelector("use").setAttribute("href",mic?"#mic-off":"#mic");
  $("listen").disabled=!mic&&(!hasMic||pending||!!switching);
  $("warm").hidden=busy||$("speech").value==="off"||!!$("timing").textContent;
  $("warm").disabled=warming;
  $("warm").lastChild.textContent=warming?"Идёт прогрев…":"Прогреть голос";
  $("interrupt").hidden=!busy;
  $("screenStop").hidden=!busy;
  $("screenInfo").textContent=$("notice").textContent||(connected?$("name").textContent:$("linkState").textContent);
  $("screenMic").disabled=$("listen").disabled;
  $("screenMic").classList.toggle("recording",!!mic);
  $("screenMic").querySelector("use").setAttribute("href",mic?"#stop":"#mic");
  const micLabel=$("listen").querySelector("span").textContent;
  $("screenMic").setAttribute("aria-label",micLabel);
  $("screenMic").querySelector("span").textContent=micLabel;
  $("screenCompose").querySelector("button").disabled=!info||!$("screenQuestion").value.trim()||pending||!!switching;
  $("sendQuestion").disabled=!info||!$("question").value.trim()||pending||!!switching;
  $("more").disabled=!info||pending||!!switching;
  $("chartIdea").hidden=!capabilities.python;
  for(const key of settings)$(key).disabled=!!mic||busy||!!switching||stopping||
    (!hasMic&&["source","asr"].includes(key));
  $("clear").disabled=!info;
  $("privacy").textContent=$("text").value==="codex"?
    "Codex получает текст и контекст."+
    (capabilities.web_search==="live"?" Веб-поиск включён.":capabilities.web_search==="cached"?" Поиск по индексу.":"")+
    (capabilities.read_board?" Статусы проектов доступны для чтения.":"")+
    (capabilities.delegation?" Можно поручать задачи агентам.":"")+
    (capabilities.python?" Python в изолированной среде.":"")+" Команды Mac и ПК отключены.":
    $("text").value==="hermes"?
    "Hermes получает текст и контекст. Профиль шлюза может хранить историю и запускать инструменты.":
    $("text").value==="direct"?
    "Запрос и контекст идут напрямую на настроенный сервер модели. Инструменты отключены.":
    "Текст и контекст отправляются выбранному провайдеру.";
  if(mic?.ready&&mic.listenUntil===null)$("privacy").textContent+=" Микрофон работает до ручного отключения.";
}
function scroll(){ $("thread").scrollTop=$("thread").scrollHeight }
function bubble(role,text) {
  $("intro").hidden=true;
  const row=document.createElement("div");
  row.className="msg "+role;
  row.textContent=text;
  $("messages").append(row);
  while($("messages").childElementCount>60){
    const oldest=$("messages").firstChild;
    display?.detach(oldest);
    oldest.remove();
  }
  scroll(); return row;
}
function replyBubble(){
  const row=bubble("assistant streaming","");
  const byline=document.createElement("div"), stamp=document.createElement("time");
  byline.className="byline";
  byline.textContent="Джарвис";
  stamp.textContent=new Date().toLocaleTimeString("ru-RU",{hour:"2-digit",minute:"2-digit"});
  byline.append(stamp);
  const body=document.createElement("div");
  body.className="message-text";
  row.append(byline,body);
  scroll();
  return {row,body};
}
function stopReply(){
  player.stop();replying=pending=false;
  response?.row.classList.remove("streaming");
  if(response&&!response.body.textContent){
    display?.detach(response.row);
    response.row.remove();
  }
  response=null;update();
}
function interrupt(){
  if(replying&&$("text").value==="hermes"&&response?.row.classList.contains("streaming"))remoteStop("checking");
  rejecting=true; stopReply();
}
function cancel(){
  mic?.followUp(0);
  interrupt();
  if(ws?.readyState===WebSocket.OPEN)send({type:"cancel"});
}
function micOff(){
  const session=mic;mic=null;
  session?.close?.();
  $("level").textContent="ВХОД  — дБ";
  $("similarity").textContent="СХОДСТВО  —";
  update();
}
function mute(){
  if(mic && ws?.readyState===1)send({type:"mute"});
  micOff();
}
function handle(e){
  if(e.remote_status)remoteStop(e.remote_status);
  else if(stopping&&["turn","cancelled","error"].includes(e.type))remoteStop();
  if(e.type==="turn"){
    rejecting=false;stopReply();notice();replying=true;first=null;
    $("timing").textContent="Жду ответ…";update();
    bubble("user",e.text);response=replyBubble();
  } else if(e.type==="cancelled"){mic?.followUp(e.follow_up_seconds??0);rejecting=false;stopReply();$("timing").textContent=""}
  else if(e.type==="error"){stopReply();notice(e.message);$("timing").textContent=""}
  else if(e.type==="notice")notice(e.message);
  else if(e.type==="provider"){
    if(e.message&&switching)$(switching.key).value=switching.previous;
    if(e.kind)$(e.kind).dataset.selected=e.key;
    if(e.kind==="speech")speechSelection.remember(e.key);
    if(e.kind==="asr")asrSelection.remember(e.key);
    switching=null;notice(e.message);
  }
  else if(e.type==="muted")micOff();
  else if(e.type==="listening")mic?.start(e.seconds);
  else if(e.type==="follow_up")mic?.followUp(e.seconds);
  else if(e.type==="meter" && mic){
    pulse((e.db+65)/50);
    $("level").textContent="ВХОД  "+Math.round(e.db)+" дБ";
    return;
  } else if(e.type==="result"){
    if(!mic?.ready||!e.matched)return;
    $("similarity").textContent="СХОДСТВО  "+(e.score==null?"—":e.score.toFixed(3));
    if(e.wake||e.follow_up){
      mic.followUp(e.follow_up_seconds);
      if(!display?.shortcut(e.text||""))interrupt();
      notice();
    }else if(!replying&&!pending&&!player.sources.size){
      notice(mic.dialogueUntil>Date.now()?"Не разобрал фразу. Повторите, пожалуйста.":
        "Голос узнал. Не разобрал обращение «Джарвис».");
    }
  } else if(!rejecting && replying){
    if(e.type==="activity"){
      const tool=({
        web:"Ищу в интернете…", board:"Читаю доску…", python:"Считаю в Python…", agents:"Работаю с агентами…"
      })[e.tool]||"Запущен инструмент…";
      $("timing").textContent=({
        tool_started:tool,tool_completed:"Инструмент завершил работу",
        subagent_started:"Запущен субагент…",approval_required:"Запрошено разрешение"
      })[e.stage]||"Жду ответ…";
    } else if(e.type==="delta"){
      if(first===null){first=e.ms;$("timing").textContent="Текст · "+seconds(first)}
      const bottom=$("thread").scrollHeight-$("thread").clientHeight-$("thread").scrollTop<70;
      response.body.textContent+=e.text;
      if(bottom)scroll();
    } else if(e.type==="text_done"){
      response.row.classList.remove("streaming");
      if(display){
        const bottom=$("thread").scrollHeight-$("thread").clientHeight-$("thread").scrollTop<70;
        display.attach(response.row,response.body.textContent);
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
      socket.send(JSON.stringify({token,harness:$("text").value,
        speech:$("speech").value,asr:$("asr").value}));
    };
    socket.onmessage=({data})=>{
      if(socket!==ws)return;
      if(typeof data!=="string"){if(!rejecting&&replying)player.play(data);return}
      const event=JSON.parse(data);
      if(event.type==="ready"){capabilities=event.capabilities||{};resolve();update();return}
      if(event.type==="turn"||event.type==="navigate"){
        for(const id of ["prismDetail","prompts"])if($(id).open)$(id).close();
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
async function ask(text,input=$("question")) {
  if(!text.trim()||pending||!info||switching)return;
  if(replying||player.sources.size)interrupt();
  pending=true;update();notice();
  try {
    await Promise.all([player.unlock(),connect()]);
    if(!pending)return;
    send({type:"ask",text});
    if(input.value===text){input.value="";input.style.height=""}
  } catch(e){pending=false;notice(e.message);update()}
}
function submitQuestion(e,input){
  e.preventDefault();
  const view=display?.shortcut(input.value);
  if(!view||view==="backlog")return ask(input.value,input);
  display.handle({type:"navigate",view});
  input.value="";input.style.height="";update();
}
$("compose").onsubmit=e=>submitQuestion(e,$("question"));
$("screenCompose").onsubmit=e=>submitQuestion(e,$("screenQuestion"));
$("screenQuestion").oninput=update;
$("question").onkeydown=e=>{
  if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();$("compose").requestSubmit()}
};
$("question").oninput=e=>{
  e.target.style.height="auto";e.target.style.height=e.target.scrollHeight+"px";update();
};
$("reactorButton").onclick=()=>$("prismDetail").showModal();
$("more").onclick=()=>{
  $("prompts").append($("examples"));
  $("prompts").showModal();
};
$("prompts").onclose=()=>$("intro").append($("examples"));
for(const b of document.querySelectorAll(".ideas button")) b.onclick=()=>{
  if($("prompts").open)$("prompts").close();
  ask(b.textContent);
};
$("interrupt").onclick=cancel;
$("screenStop").onclick=cancel;
$("screenMic").onclick=()=>$("listen").click();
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
  for(const row of $("messages").children)display?.detach(row);
  $("messages").replaceChildren();$("intro").hidden=false;
  $("timing").textContent="";notice();update();
  display?.reset();
};
$("listen").onclick=async()=>{
  if(!info.profile?.ready){location.assign("/profile");return}
  if(mic){mute();return}
  const session=mic=new MicrophoneSession();notice();update();
  try {
    await Promise.all([player.unlock(),connect()]);
    if(session!==mic)return;
    const source=$("source").value;
    if(source==="browser"){
      session.close=await capture(data=>{
        if(mic!==session||!session.ready||ws?.readyState!==1)return;
        if(ws.bufferedAmount>64000){mute();notice("Микрофон перегружен. Повторите запись.");return}
        ws.send(data);
      },()=>{if(mic===session)mute()});
      if(session!==mic){session.close();return}
    }
    send({type:"mic",source});
  } catch(e) {
    micOff();notice(e.name==="NotAllowedError"?"Разрешите доступ к микрофону браузера.":e.message);
  }
};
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
    if(info.board)display.enableWorkspace(token,info.backlog,info.native_workspace,info.agent_controls,info.collaboration,info.agent_monitors,info.local_agents)
      .catch(()=>notice("Проекты не загрузились. Обновите страницу."));
  }
  // Wake detection and other server-only providers have no browser selector.
  for(const kind of ["text","speech","asr"])
    for(const [id,label] of Object.entries(info.providers[kind]||{}))$(kind).add(new Option(label,id));
  $("speech").add(new Option("Без озвучки","off"));
  const source=$("source");
  configureSources(source,info);
  $("sourceName").hidden=!source.hidden;
  if(source.hidden){
    const [only]=source.options;
    $("sourceName").textContent=only?.text??"Недоступен";
    $("sourceName").title=only?.title??"";
  }
  $("profile").textContent=!info.profile?"Микрофон не настроен":info.profile.ready?
    "Профиль голоса · Образцов "+info.profile.count+" ↗":"Настроить голос ↗";
  speechSelection.restore(info.default_speech);
  asrSelection.restore(info.default_asr);
  update();await connect();
} catch {notice("Нет соединения с HoloStark. Обновите страницу.")}
