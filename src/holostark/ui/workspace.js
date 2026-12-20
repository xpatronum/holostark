// HoloStar project state is independent of the transient response and its agent launches.
const states=new Map([
  ["blocked","Заблокировано"],["working","В работе"],["queued","В очереди"],
  ["done","Готово"],["stopped","Остановлено"]
]);
const date=new Intl.DateTimeFormat("ru-RU",{day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"});
function element(tag,text){
  const node=document.createElement(tag);
  node.textContent=text;
  return node;
}

// Drafts stay in this tab. Only the review form can write to the queue.
export class Backlog {
  question="";
  sending=false;

  constructor(get,token,workspace){
    this.get=get;
    this.token=token;
    this.workspace=workspace;
    get("boardAccess").textContent="Ручная отправка задач";
    get("draftClose").onclick=()=>get("backlog").close();
    get("backlog").oncancel=event=>{if(this.sending)event.preventDefault()};
    get("backlog").onclose=()=>{
      this.request?.abort();
      this.original="";
      get("draftText").value="";
    };
    get("draft").onsubmit=event=>{event.preventDefault();return this.submit()};
  }

  remember(text){
    this.question=text;
    this.get("defer").hidden=!text;
  }

  async open(){
    const $=this.get, dialog=$("backlog");
    if(dialog.open)return;
    const request=this.request=new AbortController();
    this.original=this.question;
    $("draftText").value=this.original;
    $("draftClose").textContent="Отмена";
    $("draftSubmit").disabled=true;
    $("destination").replaceChildren(new Option("Выберите канал",""));
    $("draftStatus").textContent="Загружаю проекты…";
    dialog.showModal();
    try{
      const response=await fetch("/api/board",{headers:{"x-voice-token":this.token},signal:request.signal});
      if(!response.ok)throw Error();
      const data=await response.json();
      if(request.signal.aborted)return;
      const options=data.projects.flatMap(p=>p.chats.map(c=>new Option(p.title+" / "+c.title,c.run)));
      $("destination").append(...options);
      $("draftStatus").textContent=options.length?"Задачу сможет взять свободный агент канала.":"Нет доступных каналов.";
      $("draftSubmit").disabled=!options.length;
    }catch{
      if(!request.signal.aborted)$("draftStatus").textContent="Не удалось загрузить проекты HoloStar.";
    }
  }

  async submit(){
    const $=this.get, run=$("destination").value, text=$("draftText").value.trim();
    if(this.sending||!$("backlog").open||$("draftSubmit").disabled||!run||!text)return;
    this.sending=true;
    $("draftSubmit").disabled=true;
    $("draftStatus").textContent="Отправляю…";
    const controls=[$("draftClose"),$("destination"),$("draftText")];
    for(const control of controls)control.disabled=true;
    try{
      const response=await fetch("/api/board/backlog",{method:"POST",signal:AbortSignal.timeout(18000),
        headers:{"x-voice-token":this.token,"Content-Type":"application/json"},body:JSON.stringify({run,text})});
      if(response.status!==204)throw Error();
      $("draftStatus").textContent="Задача в очереди HoloStar.";
      if(this.question===this.original)this.remember("");
      if(this.workspace.visible)this.workspace.load();
    }catch{
      $("draftStatus").textContent="Отправка не подтверждена. Перед повтором проверьте доску.";
    }finally{
      $("draftClose").textContent="Закрыть";
      for(const control of controls)control.disabled=false;
      this.sending=false;
    }
  }
}

export class Workspace {
  kind="tasks";
  visible=false;
  constructor(get,token){
    this.get=get;
    this.token=token;
    get("boardRefresh").onclick=()=>this.load();
    get("boardTasks").onclick=()=>this.select("tasks");
    get("boardAgents").onclick=()=>this.select("cards");
    get("boardProject").onchange=()=>this.select(this.kind);
    get("boardState").onchange=()=>this.render();
    document.addEventListener("visibilitychange",()=>this.sync());
  }

  show(visible){
    if(visible===this.visible)return;
    this.visible=visible;
    this.sync();
  }

  sync(){
    clearTimeout(this.timer);
    if(this.visible&&!document.hidden)this.load();
    else this.request?.abort();
  }

  async load(){
    const $=this.get;
    clearTimeout(this.timer);
    this.request?.abort();
    const request=this.request=new AbortController();
    $("boardRefresh").disabled=true;
    if(!this.data)this.message("Подключаюсь к HoloStar…");
    try{
      const response=await fetch("/api/board",{headers:{"x-voice-token":this.token},signal:request.signal});
      if(!response.ok)throw Error();
      const data=await response.json();
      if(request.signal.aborted)return;
      const signature=JSON.stringify(data);
      if(this.signature!==signature){
        this.signature=signature;
        this.data=data;
        const project=$("boardProject"), selected=project.value;
        project.replaceChildren(new Option("Все проекты · "+data.projects.length,""),
          ...data.projects.map(p=>new Option(p.title,p.id)));
        if(data.projects.some(p=>p.id===selected))project.value=selected;
        this.channels=new Map(data.projects.flatMap(p=>p.chats.map(c=>[c.run,{id:p.id,name:p.title,channel:c.title}])));
        this.render();
      }
      $("boardSync").textContent="Обновлено "+new Date().toLocaleTimeString("ru-RU");
    }catch{
      if(request.signal.aborted)return;
      $("boardSync").textContent="Нет связи с HoloStar";
      if(!this.data)this.message("Доска недоступна. Проверьте API HoloStar и RethinkDB.");
    }finally{
      if(this.request===request){
        $("boardRefresh").disabled=false;
        if(this.visible&&!document.hidden)this.timer=setTimeout(()=>this.load(),15000);
      }
    }
  }

  select(kind){
    this.kind=kind;
    this.get("boardState").value="";
    this.get("boardRows").scrollTop=0;
    this.render();
  }

  message(text){
    this.get("boardMessage").textContent=text;
    this.get("boardMessage").hidden=!text;
    this.get("boardRows").hidden=!!text;
  }

  render(){
    if(!this.data)return;
    const $=this.get, project=$("boardProject").value, filter=$("boardState");
    const belongs=row=>!project||this.channels.get(row.run)?.id===project;
    const tasks=this.data.tasks.filter(belongs), agents=this.data.cards.filter(belongs);
    const showTasks=this.kind==="tasks", rows=showTasks?tasks:agents;
    $("boardTasks").setAttribute("aria-pressed",String(showTasks));
    $("boardAgents").setAttribute("aria-pressed",String(!showTasks));
    $("taskTotal").textContent=tasks.length;
    $("rosterTotal").textContent=agents.length;
    const counts=new Map();
    for(const row of rows)counts.set(row.state,(counts.get(row.state)||0)+1);
    const previous=filter.value;
    filter.replaceChildren(new Option("Все статусы",""),...[...counts].map(([key,n])=>
      new Option((states.get(key)||key)+" · "+n,key)));
    if(counts.has(previous))filter.value=previous;
    const order=[...states.keys()];
    const visible=rows.filter(row=>!filter.value||row.state===filter.value)
      .sort((a,b)=>order.indexOf(a.state)-order.indexOf(b.state)||b.ts-a.ts);
    this.message(visible.length?"":showTasks?"В этом проекте пока нет задач":"В этом проекте пока нет агентов");
    $("boardRows").replaceChildren(...visible.map(row=>this.row(row)));
  }

  row(row){
    const item=document.createElement("li"), owner=this.channels.get(row.run);
    const task=this.kind==="tasks";
    const title=task?row.title:row.callsign;
    const extra=task?row.owner||row.agent:row.title||row.role;
    const status=element("span",states.get(row.state)||row.state);
    status.dataset.state=row.state;
    const context=[owner?.name||row.run,owner?.channel,extra].filter(Boolean).join("  /  ");
    item.append(element("strong",title),status,element("small",context),element("time",date.format(row.ts)));
    return item;
  }
}
