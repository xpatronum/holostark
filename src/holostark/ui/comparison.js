import {capture} from "./capture.js";

// Only an explicit start opens the comparison socket. No audio or scores are persisted.
export function setupComparison($, token, detectors, hasMic, mute) {
  const dialog=$("wake-dialog"), kind=$("trial-kind"), state=$("trial-state");
  const cards=Object.entries(detectors).map(([id,label])=>{
    const card=document.createElement("article");
    const title=document.createElement("strong"), verdict=document.createElement("b");
    title.textContent=label;
    card.append(title,verdict);
    function metric(name){
      const line=document.createElement("div"), value=document.createElement("span");
      line.textContent=name;line.append(value);card.append(line);
      return value;
    }
    const positive=metric("С именем"), negative=metric("Ложные вызовы");
    const choose=document.createElement("button");
    choose.setAttribute("aria-label","Выбрать "+label+" для диалога");
    choose.onclick=()=>{
      if(active||hasMic())return;
      $("wake").value=id;
      $("wake").onchange();
      controls();
      state.textContent=label+" будет использоваться при следующем включении микрофона.";
    };
    card.append(choose);
    $("trial-results").append(card);
    return {id,verdict,positive,negative,choose};
  });
  let active, attempts;
  function reset(){
    attempts={positive:0,negative:0};
    for(const card of cards){
      card.hits={positive:0,negative:0};
      card.positive.textContent=card.negative.textContent="—";
      card.verdict.textContent="Нет попыток";
      delete card.verdict.dataset.good;
    }
  }
  function controls(){
    const occupied=hasMic();
    $("trial-mute").hidden=!occupied;
    $("trial-start").hidden=!!active||occupied;
    $("trial-cancel").hidden=!active;
    $("trial-reset").disabled=!!active||!(attempts.positive+attempts.negative);
    kind.disabled=!!active;
    for(const card of cards){
      const selected=$("wake").value===card.id;
      card.choose.textContent=selected?"Выбран":"Выбрать";
      card.choose.setAttribute("aria-pressed",String(selected));
      card.choose.disabled=occupied||!!active;
    }
  }
  function prompt(){
    controls();
    state.textContent=hasMic()?"Сначала остановите микрофон диалога. После теста включите его вручную.":
      "Нажмите «Начать попытку» и дождитесь сигнала на экране.";
  }
  function score(group,hits){
    if(cards.some(c=>typeof hits?.[c.id]!=="boolean"))return false;
    attempts[group]++;
    for(const card of cards){
      const hit=hits[card.id];
      if(hit)card.hits[group]++;
      card[group].textContent=card.hits[group]+" / "+attempts[group];
      card.verdict.dataset.good=String(hit===(group==="positive"));
      card.verdict.textContent=group==="positive"?(hit?"Имя услышано":"Пропуск"):(hit?"Ложный вызов":"Без вызова");
    }
    return true;
  }
  function finish(trial,message){
    if(!trial||active!==trial)return;
    active=null;
    clearTimeout(trial.timer);
    trial.abort.abort();
    trial.socket?.close();
    $("trial-level").value=-80;
    $("trial-db").textContent="— дБ";
    state.textContent=message;
    controls();
  }
  async function start(){
    if(active||!dialog.open||hasMic())return;
    const source=$("source").value, group=kind.value;
    const trial=active={abort:new AbortController()};
    controls();
    state.textContent="Подключаю микрофон…";
    const end=message=>finish(trial,message);
    trial.timer=setTimeout(()=>end("Время ожидания истекло. Попробуйте ещё раз."),30000);
    try {
      if(source==="browser"){
        await capture(data=>{
          const socket=trial.socket;
          if(active!==trial||!trial.ready||socket?.readyState!==WebSocket.OPEN)return;
          if(socket.bufferedAmount>64000){end("Поток микрофона перегружен. Повторите попытку.");return}
          socket.send(data);
        },()=>end("Потерян сигнал микрофона."),trial.abort.signal);
      }
      if(active!==trial)return;
      const socket=trial.socket=new WebSocket("ws://"+location.host+"/compare-wake");
      socket.onopen=()=>{if(active===trial)socket.send(JSON.stringify({token,source}))};
      socket.onclose=()=>end("Соединение прервано. Попробуйте ещё раз.");
      socket.onmessage=({data})=>{
        if(active!==trial)return;
        const e=JSON.parse(data);
        if(e.type==="listening"){
          trial.ready=true;
          state.textContent=group==="positive"?"Говорите сейчас. Начните со слова «Джарвис».":"Говорите сейчас. Произнесите фразу без имени.";
        } else if(e.type==="meter"){
          $("trial-level").value=e.db;
          $("trial-db").textContent=Math.round(e.db)+" дБ";
        } else if(e.type==="comparison"){
          end(score(group,e.hits)?"Попытка учтена. Длина фразы "+Number(e.seconds).toFixed(2).replace(".",",")+" с.":
            "Неполный результат. Повторите попытку.");
        } else if(e.type==="error")end(e.message);
      };
    } catch(e){end(e.name==="NotAllowedError"?"Разрешите доступ к микрофону браузера.":e.message)}
  }
  reset();
  $("compare").onclick=()=>{
    $("trial-source").textContent=$("source").value==="windows"?"WINDOWS · AEC":"БРАУЗЕР";
    prompt();
    dialog.showModal();
  };
  $("trial-mute").onclick=()=>{mute();prompt()};
  $("trial-start").onclick=start;
  $("trial-cancel").onclick=()=>finish(active,"Попытка отменена.");
  $("trial-reset").onclick=()=>{reset();prompt()};
  $("trial-close").onclick=()=>dialog.close();
  dialog.onclose=()=>{if(!dialog.open)finish(active,"")};
  window.addEventListener("pagehide",()=>finish(active,""));
}
