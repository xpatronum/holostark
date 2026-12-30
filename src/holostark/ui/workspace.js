import {bind, label, t} from "./i18n.js";
import {BoardError, channelPath} from "./board-view.js";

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
    label($("draftClose"),"Отмена","Cancel");
    $("draftSubmit").disabled=true;
    $("destination").replaceChildren(label(new Option("",""),"Выберите канал","Choose a channel"));
    label($("draftStatus"),"Загружаю проекты…","Loading projects…");
    dialog.showModal();
    try{
      const response=await fetch("/api/board",{headers:{"x-voice-token":this.token},signal:request.signal});
      if(!response.ok)throw Error();
      const data=await response.json();
      if(request.signal.aborted)return;
      const options=data.projects.flatMap(p=>p.chats.map(c=>bind(new Option(channelPath(c,p),c.run),()=>channelPath(c,p))));
      $("destination").append(...options);
      if(run&&options.some(option=>option.value===run))$("destination").value=run;
      bind($("draftStatus"),()=>options.length ?
        t("Задачу сможет взять свободный агент канала.","An available agent in this channel can pick up your task.") :
        t("Нет доступных каналов.","No channels available."));
      $("draftSubmit").disabled=!options.length;
    }catch{
      if(!request.signal.aborted)label($("draftStatus"),"Не удалось загрузить проекты HoloStark.","Could not load HoloStark projects.");
    }
  }

  async submit(){
    const $=this.get, run=$("destination").value, text=$("draftText").value.trim();
    if(this.sending||!$("backlog").open||$("draftSubmit").disabled||!run||!text)return;
    this.sending=true;
    $("draftSubmit").disabled=true;
    label($("draftStatus"),"Отправляю…","Sending…");
    const controls=[$("draftClose"),$("destination"),$("draftText")];
    for(const control of controls)control.disabled=true;
    try{
      const response=await fetch("/api/board/backlog",{method:"POST",signal:AbortSignal.timeout(18000),
        headers:{"x-voice-token":this.token,"Content-Type":"application/json"},body:JSON.stringify({run,text})});
      if(response.status!==204)throw Error();
      label($("draftStatus"),"Задача в очереди HoloStark.","Task queued in HoloStark.");
      if(this.question===this.original)this.remember("");
      this.workspace?.sync();
    }catch{
      label($("draftStatus"),"Отправка не подтверждена. Перед повтором проверьте доску.",
        "Could not confirm submission. Check the board before trying again.");
    }finally{
      label($("draftClose"),"Закрыть","Close");
      for(const control of controls)control.disabled=false;
      this.sending=false;
    }
  }
}

// One outstanding long poll per visible board, including after reconnects.
export class BoardFeed {
  constructor(token, native, receive, status) {
    this.headers = {"x-voice-token":token};
    this.native = native;
    this.receive = receive;
    this.status = status;
  }

  async request(path, data, signal) {
    const response = await fetch("/api/workspace" + path,{
      headers:{...this.headers, "Content-Type":"application/json"}, signal,
      method:data ? "POST" : "GET", body:data ? JSON.stringify(data) : undefined
    });
    if (response.status === 204) return null;
    const value = await response.json();
    if (!response.ok) {
      if (value.error) throw Error(value.error);
      throw new BoardError("Проверьте поля формы и подключение.","Check the form and your connection.");
    }
    return value;
  }

  stop() {
    clearTimeout(this.timer);
    this.controller?.abort();
  }

  start() {
    this.stop();
    const request = this.controller = new AbortController();
    this.poll(request.signal);
  }

  async poll(signal, revision) {
    let delay = this.native ? 50 : 4000;
    try {
      let data;
      if (this.native) {
        data = await this.request(revision ? "?after=" + encodeURIComponent(revision) : "",null,signal);
      } else {
        const res = await fetch("/api/board?timeline=true",{headers:this.headers,signal});
        if (!res.ok) throw new BoardError("Нет связи с HoloStark.","No connection to HoloStark.");
        data = await res.json();
        const signature = JSON.stringify(data);
        if (signature === revision) data = null;
        else revision = signature;
      }
      if (signal.aborted) return;
      if (!data) this.onIdle?.();
      if (data) {
        this.receive(data);
        if (this.native) revision = data.revision;
      }
      this.status(true);
    } catch (err) {
      if (signal.aborted) return;
      this.status(false,err);
      delay = 3500;
      revision = null;
    }
    if (!signal.aborted) this.timer = setTimeout(() => this.poll(signal,revision),delay);
  }
}
