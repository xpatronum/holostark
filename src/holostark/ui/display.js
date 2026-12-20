// HoloStar shares the console's socket, input and audio controls. Navigation is local.
export class HoloStar {
  constructor(get) {
    this.get=get;
    get("answerView").onclick=()=>this.select("answer");
    get("agentsView").onclick=()=>this.select("agents");
    window.addEventListener("hashchange",()=>this.route());
    this.reset();
    this.route();
  }

  reset() {
    this.live=false;
    this.last=null;
    this.answer=null;
    this.result=null;
    this.count=0;
    this.get("screenAgents").replaceChildren();
    this.select("answer");
  }

  shortcut(text) {
    const words=text.toLowerCase().replaceAll("ё","е").match(/[а-яa-z0-9]+/g)||[];
    if(["джарвис","джервис","джарвес","jarvis"].includes(words[0]))words.shift();
    if(["пожалуйста","please"].includes(words[0]))words.shift();
    if(["пожалуйста","please"].includes(words.at(-1)))words.pop();
    return this.shortcuts?.get(words.join(" "));
  }

  route() {
    const $=this.get;
    const show=location.hash ? location.hash==="#board" : document.body.dataset.view==="board";
    $("display").hidden=!show;
    $("desk").classList.toggle("presenting",show);
    $(show?"voiceNav":"boardNav").removeAttribute("aria-current");
    $(show?"boardNav":"voiceNav").setAttribute("aria-current","page");
    $("screenLink").href=show?"#voice":"#board";
    $("screenLink").lastChild.textContent=show?"Вернуться к ассистенту":"Вывести на экран";
  }

  open(view) {
    if(view==="last")this.result=this.last||this.answer;
    if(view!=="screen")this.select(view==="agents"?"agents":"answer");
    if(this.get("display").hidden){
      history.replaceState(null,"","#board");
      this.route();
      this.get("display").scrollIntoView({block:"nearest"});
    }
  }

  attach(message) {
    const text=message.textContent;
    const show=document.createElement("button");
    show.className="present";
    show.textContent="На экран";
    show.onclick=()=>{
      this.result={title:"Ответ",text};
      this.open("answer");
    };
    message.append(show);
  }

  handle(event) {
    switch(event.type){
      case "navigate":
        if(event.view==="voice"){
          history.replaceState(null,"","#voice");
          this.route();
        } else this.open(event.view);
        break;
      case "turn":
        this.live=true;
        this.count=0;
        this.get("screenAgents").replaceChildren();
        this.answer={title:"Ответ",text:""};
        this.result=this.answer;
        this.select("answer");
        break;
      case "display":
        if(!this.live)return;
        this.result=event.view==="card"?{title:event.title,text:event.text}:this.answer;
        this.open("answer");
        break;
      case "activity":
        if(this.live && event.stage==="subagent_started")this.agent();
        break;
      case "delta":
        if(!this.live)return;
        this.answer.text+=event.text;
        if(this.result===this.answer){
          const output=this.get("screenText");
          if(!output.firstChild)output.append(document.createTextNode(""));
          output.firstChild.appendData(event.text);
        }
        break;
      case "text_done":
        this.last=this.answer;
        this.live=false;
        this.render();
        break;
      case "done":
      case "cancelled":
      case "error":
        if(this.live && this.result===this.answer)this.result=this.last;
        this.answer=null;
        this.live=false;
        this.render();
        break;
    }
  }

  agent() {
    const $=this.get, list=$("screenAgents");
    const row=document.createElement("li");
    const name=document.createElement("strong"), stamp=document.createElement("time");
    name.textContent="Агент "+String(++this.count).padStart(2,"0");
    stamp.textContent=new Date().toLocaleTimeString("ru-RU");
    row.append(name,"Запуск подтверждён",stamp);
    list.prepend(row);
    if(list.childElementCount>50)list.lastElementChild.remove();
    if(this.count===1)this.open("agents");
    else this.render();
  }

  renderResult() {
    const output=this.get("screenText"), text=this.result?.text||"";
    this.get("screenTitle").textContent=this.result?.title||"";
    // Only promote complete, unambiguous numbered lists. Keep other text literal.
    const lines=text.trim().split(/\n+/);
    if((this.live && this.result===this.answer) || lines.length<2 || lines.length>50 || !lines.every((line,i)=>line.startsWith((i+1)+". "))){
      output.textContent=text;
      return;
    }
    const list=document.createElement("ol");
    for(const line of lines){
      const item=document.createElement("li");
      item.textContent=line.slice(line.indexOf(" ")+1);
      list.append(item);
    }
    output.replaceChildren(list);
  }

  select(view) {
    this.view=view;
    this.render();
    this.get("screenResult").scrollTop=0;
  }

  render() {
    const $=this.get, agents=this.view==="agents";
    const empty=agents?!this.count:!this.result;
    $("display").classList.toggle("empty",empty);
    $("answerView").setAttribute("aria-pressed",String(!agents));
    $("agentsView").setAttribute("aria-pressed",String(agents));
    $("agentCount").textContent=this.count;
    $("badge").hidden=!this.count;
    $("badge").textContent=this.count;
    $("screenEmpty").hidden=!empty;
    $("screenEmpty").querySelector("h3").textContent=agents?"Агенты пока не запускались":"Что вывести на экран?";
    $("screenEmpty").querySelector("p").textContent=agents?
      "Здесь появятся запуски, о которых сообщит ассистент.":
      "Скажите «Джарвис, выведи на экран план» или выберите ответ из диалога.";
    $("screenAgents").hidden=!agents||empty;
    $("screenResult").hidden=agents||empty;
    this.renderResult();
    $("screenStatus").textContent=empty?"":agents?
      (this.count>50?"Последние 50 запусков":"Запуски в этом запросе") :
      this.live&&this.result===this.answer?"Готовлю ответ…":"";
  }
}
