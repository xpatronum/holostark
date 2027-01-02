import {bind, label, locale, onLanguageChange, serverMessage, t} from "./i18n.js";
import {reactor} from "./reactor.js";
import {activationGuide, capture, configureSources, ProviderSelection} from "./capture.js";
import {HoloStar} from "./display.js";
import {renderAnswer} from "./answer.js";

const $=id=>document.getElementById(id);
const token=document.querySelector("meta[name=voice-token]").content;
const pulse=reactor($("reactor"),$("samples"));
let info, ws, mic, muting=false, response, warming=false, pending=false, replying=false, rejecting=false, first;
let switching, stopping=false, capabilities={};
const settings=["source","asr","text","speech"];
const send=data=>ws.send(JSON.stringify(data));
const seconds=ms=>(ms/1000).toFixed(2).replace(".",t(",","."))+t(" с"," s");

const speechSelection=new ProviderSelection($("speech"),"holostark.speech");
const asrSelection=ProviderSelection.recognition($("asr"));

function configureProviders() {
  // An unenrolled profile can still offer setup. Wake detection stays server-side.
  for(const kind of ["text","speech","asr"])
    for(const [id,name] of Object.entries(info.providers[kind]||{}))$(kind).add(new Option(name,id));
  $("speechSetting").hidden=!$("speech").options.length;
  $("speech").add(label(new Option("","off"),"Без озвучки","Off"));
  speechSelection.restore(info.default_speech);
  const hasInput=(info.microphone??!!info.profile) && !!$("asr").options.length;
  for(const id of ["listen","screenMic","meters","sourceSetting","asrSetting"])
    $(id).hidden=!hasInput;
  for(const id of ["profileNav","profile","similarity"])$(id).hidden=!hasInput||!info.profile;
  if(!hasInput)return;
  asrSelection.restore(info.default_asr);
  configureSources($("source"),info,$("sourceName"));
  if(info.profile)bind($("profile"),()=>info.profile.ready?
    t("Профиль голоса · Образцов ","Voice profile · Samples ")+info.profile.count+" ↗":
    t("Настроить голос ↗","Set up voice ↗"));
  if((!info.profile||info.profile.ready) && $("source").value)
    label($("introPrompt"),"Задайте вопрос голосом или напишите сообщение.","Ask a question out loud or type a message.");
}

class MicrophoneSession {
  ready=false;
  dialogueUntil=0;
  start(seconds) {
    this.ready=true;
    this.listenUntil=Number.isFinite(seconds)?Date.now()+seconds*1000:null;
  }
  // This clock only displays the window granted by the server.
  followUp(seconds) {
    if(!this.ready||info.activation==="manual"||!Number.isFinite(seconds))return;
    this.dialogueUntil=seconds>0?Date.now()+seconds*1000:0;
  }
  render() {
    const now=Date.now(), active=this.dialogueUntil>now;
    const until=active?this.dialogueUntil:this.listenUntil;
    const mode=$("mic-mode"), timer=$("mic-timer");
    const label=info.activation==="manual"?t("Слушаю одну фразу","Listening for one phrase"):
      active?t("Можно без имени","No wake word needed"):
      info.wake_name?t(`Жду «${info.wake_name}»`,`Waiting for “${info.wake_name}”`):
      t("Жду слово активации","Waiting for the wake word");
    if(mode.textContent!==label)mode.textContent=label;
    timer.hidden=until===null;
    if(timer.hidden)return;
    const left=Math.max(0,Math.ceil((until-now)/1000));
    timer.setAttribute("aria-label",active?t("До следующего запроса слова активации","Time before the wake word is required"):
      t("До выключения микрофона","Time until the microphone turns off"));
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
if(display)display.onWorkspace=active=>{
  if(active){
    player.stop();
    if(mic)mute();
    else if(info)update();
    for(const id of ["prismDetail","prompts"])if($(id).open)$(id).close();
  }else if(info)connect().catch(()=>{});
};

function notice(ru="",en) {
  const node=$("notice");
  bind(node,()=>en?t(ru,en):serverMessage(ru));
  node.hidden=!ru;
  $("screenInfo").textContent=node.textContent||$("name").textContent;
}
function remoteStop(status){
  const line=$("remote-stop");
  stopping=status==="checking";
  bind(line,()=>({
    checking:t("Запрошена остановка агента…","Requesting agent shutdown…"),
    unconfirmed:t("Остановка агента не подтверждена. Проверьте запуск у провайдера.",
      "Couldn’t confirm the agent stopped. Check the run with the provider."),
    cancelled:t("Агент остановлен.","Agent stopped."),
    interrupted:t("Работа агента прервана.","Agent interrupted."),
    completed:t("Агент уже завершил работу.","Agent already finished."),
    failed:t("Агент завершил работу с ошибкой.","Agent failed.")
  })[status]||"");
  line.classList.toggle("confirmed",status!=="unconfirmed");
  line.hidden=!line.textContent;
}
function privacy() {
  switch($("text").value){
    case "codex": return [
      t("Codex получает текст и контекст.","Codex receives your message and context."),
      capabilities.web_search==="live"&&t("Веб-поиск включён.","Live web search is on."),
      capabilities.web_search==="cached"&&t("Поиск по индексу.","Search uses a cached index."),
      capabilities.read_board&&t("Статусы проектов доступны для чтения.","Codex can read project status."),
      capabilities.delegation&&t("Можно поручать задачи агентам.","You can delegate tasks to agents."),
      capabilities.python&&t("Python в изолированной среде.","Python runs in a sandbox."),
      t("Команды Mac и ПК отключены.","Mac and PC commands are off.")
    ].filter(Boolean).join(" ");
    case "hermes": return t("Hermes получает текст и контекст. Профиль шлюза может хранить историю и запускать инструменты.",
      "Hermes receives your message and context. The gateway profile can store history and run tools.");
    case "direct": return t("Запрос и контекст идут напрямую на настроенный сервер модели. Инструменты отключены.",
      "Your request and context go directly to the configured model server. Tools are off.");
    default: return t("Текст и контекст отправляются выбранному провайдеру.",
      "The selected provider receives your message and context.");
  }
}
function update() {
  const playing=player.sources.size>0, busy=replying||playing||pending;
  const hasMic=!!$("source").value;
  const needsProfile=info?.profile&&!info.profile.ready;
  const connected=ws?.readyState===WebSocket.OPEN;
  $("linkDot").classList.toggle("on",connected);
  $("linkState").textContent=connected?t("На связи","Connected"):ws?t("Подключение","Connecting"):t("Нет связи","Offline");
  $("hud").dataset.state=playing?"speaking":busy?"thinking":mic?.ready?"listening":"idle";
  $("name").textContent=playing?t("Говорю","Speaking"):pending||replying?t("Думаю…","Thinking…"):
    mic?(mic.ready?t("Слушаю","Listening"):t("Подключаю микрофон…","Connecting microphone…")):t("Готов к работе","Ready");
  $("guide").hidden=!!mic?.ready;
  $("mic-status").hidden=!mic?.ready;
  if(mic?.ready)mic.render();
  else $("guide").textContent=playing?t("Можно прервать ответ","You can interrupt this reply"):
    busy?t("Готовлю ответ","Preparing a reply"):
    !hasMic?t("Доступен ввод с клавиатуры","Type a message to get started"):needsProfile?
    t("Для голосового ввода запишите фразы в профиле","Record phrases in your profile to use voice input"):
    activationGuide(info);
  $("listen").classList.toggle("recording",!!mic);
  $("listen").querySelector("span").textContent=mic?t("Выключить микрофон","Turn off microphone"):
    !hasMic?t("Микрофон недоступен","Microphone unavailable"):needsProfile?
    t("Настроить микрофон","Set up microphone"):t("Включить микрофон","Turn on microphone");
  $("listen").querySelector("use").setAttribute("href",mic?"#mic-off":"#mic");
  $("listen").disabled=!mic&&(!hasMic||muting||pending||!!switching);
  $("warm").hidden=!info||busy||$("speech").value==="off"||!!$("timing").textContent;
  $("warm").disabled=warming||$("warm").hidden;
  $("warm").lastChild.textContent=warming?t("Идёт прогрев…","Warming up…"):t("Прогреть голос","Warm up voice");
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
    (!hasMic&&["source","asr"].includes(key))||(key==="speech"&&$("speechSetting").hidden);
  $("clear").disabled=!info;
  const audioNotice=hasMic?t("Звук микрофона передаётся настроенным голосовым сервисам.",
    "Configured voice services receive your microphone audio."):"";
  $("screenMic").title=$("listen").title=audioNotice;
  $("privacy").textContent=(audioNotice?audioNotice+" ":"")+privacy()+(mic?.ready&&info.activation!=="manual"&&mic.listenUntil===null?
    t(" Микрофон работает до ручного отключения."," The microphone stays on until you turn it off."):"");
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
  const who=label(document.createElement("span"),"Джарвис","Jarvis");
  const now=new Date();
  bind(stamp,()=>now.toLocaleTimeString(locale(),{hour:"2-digit",minute:"2-digit",hourCycle:"h23"}));
  byline.append(who,stamp);
  const body=document.createElement("div");
  body.className="message-text";
  row.append(byline,body);
  scroll();
  return {row,body,text:""};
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
function resetMeters(){
  label($("level"),"ВХОД  — дБ","INPUT  — dB");
  label($("similarity"),"СХОДСТВО  —","MATCH  —");
}
function micOff(awaitingMute=false){
  muting=awaitingMute;
  const session=mic;mic=null;
  session?.close?.();
  resetMeters();
  update();
}
function mute(){
  // No server session exists while the browser is asking for permission.
  const requested=mic?.requested && ws?.readyState===WebSocket.OPEN;
  if(requested)send({type:"mute"});
  micOff(requested);
}
// A warmup timer must never clear a later reply's timings.
let warmReset;
function timing(render=()=>""){
  clearTimeout(warmReset);
  bind($("timing"),render);
}
const waiting=()=>t("Жду ответ…","Waiting for a reply…");
const textLatency=()=>t("Текст · ","Text · ")+seconds(first);
function activity({tool,stage}){
  if(stage==="tool_started")return ({
    web:t("Ищу в интернете…","Searching the web…"),
    board:t("Читаю доску…","Reading the board…"),
    python:t("Считаю в Python…","Running Python…"),
    agents:t("Работаю с агентами…","Working with agents…")
  })[tool]||t("Запущен инструмент…","Running a tool…");
  return ({
    tool_completed:t("Инструмент завершил работу","Tool finished"),
    subagent_started:t("Запущен субагент…","Subagent started…"),
    approval_required:t("Запрошено разрешение","Approval requested")
  })[stage]||waiting();
}
function handle(e){
  if(e.remote_status)remoteStop(e.remote_status);
  else if(stopping&&["turn","cancelled","error"].includes(e.type))remoteStop();
  if(e.type==="turn"){
    rejecting=false;stopReply();notice();replying=true;first=null;
    timing(waiting);update();
    bubble("user",e.text);response=replyBubble();
  } else if(e.type==="cancelled"){mic?.followUp(e.follow_up_seconds??0);rejecting=false;stopReply();timing()}
  else if(e.type==="error"){stopReply();notice(e.message);timing()}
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
    const db=Math.round(e.db);
    label($("level"),"ВХОД  "+db+" дБ","INPUT  "+db+" dB");
    return;
  } else if(e.type==="result"){
    if(!mic?.ready||e.matched===false||(info.profile&&!e.matched))return;
    const match=e.score==null?"—":e.score.toFixed(3);
    label($("similarity"),"СХОДСТВО  "+match.replace(".",","),"MATCH  "+match);
    if(e.wake||e.follow_up||(e.manual&&e.text?.trim())){
      mic.followUp(e.follow_up_seconds);
      if(!display?.shortcut(e.text||""))interrupt();
      notice();
    }else if(!replying&&!pending&&!player.sources.size){
      if(mic.dialogueUntil>Date.now()||e.manual)notice("Не разобрал фразу. Повторите, пожалуйста.","I didn’t catch that. Please try again.");
      else if(info.profile)notice("Голос узнал. Не услышал слово активации.","Voice recognized. I didn’t hear the wake word.");
      else notice("Не услышал слово активации.","I didn’t hear the wake word.");
    }
  } else if(!rejecting && replying){
    if(e.type==="activity"){
      timing(()=>activity(e));
    } else if(e.type==="delta"){
      if(first===null){first=e.ms;timing(textLatency)}
      const bottom=$("thread").scrollHeight-$("thread").clientHeight-$("thread").scrollTop<70;
      response.text+=e.text;
      renderAnswer(response.body,response.text,true);
      if(bottom)scroll();
    } else if(e.type==="text_done"){
      response.row.classList.remove("streaming");
      renderAnswer(response.body,response.text);
      if(display){
        const bottom=$("thread").scrollHeight-$("thread").clientHeight-$("thread").scrollTop<70;
        display.attach(response.row,response.text);
        if(bottom)scroll();
      }
      if(!player.rate&&$("notice").hidden&&$("speech").value!=="off")
        timing(()=>(first===null?"":textLatency()+"   /   ")+t("Синтез речи…","Synthesizing speech…"));
    } else if(e.type==="audio"&&!display?.inWorkspace){
      player.rate=e.rate;
      if(!e.cue)timing(()=>textLatency()+t("   /   Звук · ","   /   Audio · ")+seconds(e.ms));
    } else if(e.type==="speech_error"){
      player.stop();notice(e.message);timing(textLatency);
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
  if(mic?.ready||muting)micOff();
  const socket=ws=new WebSocket("ws://"+location.host+"/dialogue");
  socket.binaryType="arraybuffer";
  update();
  ready=new Promise((resolve,reject)=>{
    socket.onopen=()=>{
      for(const key of ["speech","asr"])$(key).dataset.selected=$(key).value;
      socket.send(JSON.stringify({token,harness:$("text").value,
        speech:$("speech").value,asr:$("asrSetting").hidden?undefined:$("asr").value}));
    };
    socket.onmessage=({data})=>{
      if(socket!==ws)return;
      if(typeof data!=="string"){if(!display?.inWorkspace&&!rejecting&&replying)player.play(data);return}
      const event=JSON.parse(data);
      if(event.type==="ready"){
        capabilities=event.capabilities||{};
        if(event.speech==="off"){
          $("speech").dataset.selected=$("speech").value="off";
          notice(event.message);
        }
        resolve();update();return;
      }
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
      ws=null;micOff();stopReply();notice("Соединение прервано. Повторите запрос или обновите страницу.",
        "Connection lost. Try again or reload the page.");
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
  if($("warm").disabled||$("warm").hidden)return;
  warming=true;notice();update();
  try{
    const voice=$("speech").value;
    const r=await fetch("/api/warmup?speech="+encodeURIComponent(voice),{method:"POST",headers:{"X-Voice-Token":token}});
    const result=await r.json();
    if(!r.ok)return result.error?notice(result.error):notice("Ошибка прогрева.","Voice warmup failed.");
    if(!replying&&!pending&&$("speech").value===voice){
      timing(()=>t("Голос готов · ","Voice ready · ")+seconds(result.ms));
      warmReset=setTimeout(()=>{timing();update()},600000);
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
  timing();notice();update();
  display?.reset();
};
$("listen").onclick=async()=>{
  if($("listen").disabled)return;
  if(info.profile&&!info.profile.ready){location.assign("/profile");return}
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
    session.requested=true;
  } catch(e) {
    if(session!==mic)return;
    micOff();
    if(e.name==="NotAllowedError")notice("Разрешите доступ к микрофону браузера.","Allow microphone access in your browser.");
    else notice(e.message);
  }
};
for (const key of settings) $(key).onchange=()=>{
  if($(key).disabled)return;
  if(key==="text"){
    $("clear").click();disconnect();
    notice("Провайдер изменён. Начат новый диалог.","Provider changed. Started a new chat.");
    connect().catch(()=>{});
  }else if(key==="speech"||key==="asr"){
    if(ws?.readyState===WebSocket.OPEN){
      switching={key,previous:$(key).dataset.selected};
      send({type:"provider",kind:key,key:$(key).value});
    }
    timing();update();
  }
};
function clock(){
  $("clock").textContent=new Date().toLocaleTimeString(locale(),{hourCycle:"h23"});
  if(mic?.ready)mic.render();
}
window.addEventListener("pagehide",disconnect);
onLanguageChange(()=>{
  clock();
  if(info)update();
  else $("screenInfo").textContent=$("notice").textContent;
});
resetMeters();
clock();setInterval(clock,1000);
try {
  const r=await fetch("/api/status"); if(!r.ok)throw Error();
  info=await r.json();
  if(display){
    display.wakeName=info.wake_name;
    display.shortcuts=new Map(Object.entries(info.shortcuts));
    if(!info.board)label($("workspaceState"),"Источник проектов не подключён.","No project source connected.");
    else display.enableWorkspace(token,info.backlog,info.native_workspace,info.agent_controls,info.collaboration,info.agent_monitors,info.local_agents)
      .catch(()=>label($("workspaceState"),"Проекты не загрузились. Обновите страницу.","Couldn’t load projects. Reload the page."));
  }
  configureProviders();
  update();
  if(!display?.inWorkspace)await connect();
} catch {
  if(!info){
    label($("linkState"),"Нет связи","Offline");
    label($("workspaceState"),"Нет соединения с HoloStark. Обновите страницу.","Can’t reach HoloStark. Reload the page.");
  }
  notice("Нет соединения с HoloStark. Обновите страницу.","Can’t reach HoloStark. Reload the page.");
}
