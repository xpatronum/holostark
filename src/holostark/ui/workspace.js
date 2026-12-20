// Drafts stay in this tab. Only the review form can write to the queue.
export class Backlog {
  question="";
  sending=false;

  constructor(get,token,workspace){
    this.get=get;
    this.token=token;
    this.workspace=workspace;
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

  async open(text=this.question,run=""){
    const $=this.get, dialog=$("backlog");
    if(dialog.open)return;
    const request=this.request=new AbortController();
    this.original=text;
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
      if(run&&options.some(option=>option.value===run))$("destination").value=run;
      $("draftStatus").textContent=options.length?"Задачу сможет взять свободный агент канала.":"Нет доступных каналов.";
      $("draftSubmit").disabled=!options.length;
    }catch{
      if(!request.signal.aborted)$("draftStatus").textContent="Не удалось загрузить проекты HoloStark.";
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
      $("draftStatus").textContent="Задача в очереди HoloStark.";
      if(this.question===this.original)this.remember("");
      this.workspace?.sync();
    }catch{
      $("draftStatus").textContent="Отправка не подтверждена. Перед повтором проверьте доску.";
    }finally{
      $("draftClose").textContent="Закрыть";
      for(const control of controls)control.disabled=false;
      this.sending=false;
    }
  }
}
