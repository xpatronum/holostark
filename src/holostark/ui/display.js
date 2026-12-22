import {Backlog} from "./workspace.js";
import {Analytics,PythonChart} from "./analytics.js";

// One dialogue connection, two independently resizable views.
export class HoloStar {
  mode = "analytics";

  constructor(get) {
    this.get=get;
    for(const mode of ["projects","split","analytics"]) get(mode+"View").onclick=()=>this.select(mode);
    window.addEventListener("hashchange",()=>this.route());
    get("showPython").onclick=()=>this.showChart(true);
    get("showSummary").onclick=()=>this.showChart(false);
    this.reset();
    this.route();
  }

  async enableWorkspace(token,backlog,native,controls,collaboration) {
    const $=this.get;
    const {ProjectBoard}=await import("./holostar.js");
    this.projects=new ProjectBoard($,token,native,controls,collaboration);
    this.analytics=new Analytics($,token);
    this.projects.onProjects=projects=>this.analytics.options(projects);
    this.analytics.onProject=id=>this.projects.focusProject(id);
    if(backlog){
      this.backlog=new Backlog($,token,this.projects);
      this.projects.addTask=run=>this.backlog.open("",run);
    }
    $("boardIdea").hidden=false;
    $("modes").hidden=false;
    this.mode="projects";
    this.route();
  }

  showChart(active) {
    this.chartVisible=active;
    this.get("pythonChart").hidden=!active;
    this.get("showPython").setAttribute("aria-pressed",String(active));
    this.get("showSummary").setAttribute("aria-pressed",String(!active));
    this.analytics?.show(!active && !this.get("display").hidden && this.mode!=="projects");
  }

  reset() {
    this.chart?.clear();
    this.chartVisible=false;
    this.get("reportSwitch").hidden=true;
    this.backlog?.remember("");
    this.live=false;
    this.last=null;
    this.answer=null;
    this.result=null;
    this.count=0;
    this.get("screenAgents").replaceChildren();
    this.analytics?.clear();
    this.render();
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
    const show=location.hash ? /^#(?:board|workspace)(?:\?|$)/.test(location.hash) : document.body.dataset.view==="board";
    $("display").hidden=!show;
    $("desk").classList.toggle("presenting",show);
    $(show?"voiceNav":"boardNav").removeAttribute("aria-current");
    $(show?"boardNav":"voiceNav").setAttribute("aria-current","page");
    this.select(this.mode);
  }

  select(mode) {
    const $=this.get;
    this.mode=this.projects?mode:"analytics";
    const visible=!$("display").hidden;
    $("canvases").dataset.mode=this.mode;
    $("insights").hidden=this.mode==="projects";
    this.projects?.route(visible && this.mode!=="analytics");
    this.analytics?.show(visible && this.mode!=="projects" && !this.chartVisible);
    for(const key of ["projects","split","analytics"])
      $(key+"View").setAttribute("aria-pressed",String(this.mode===key));
    this.render();
  }

  open(view) {
    if(view==="last")this.result=this.last||this.answer;
    const projects=this.projects;
    const directory=["workspace","tasks","roster","screen"].includes(view);
    this.mode=projects&&directory?"projects":projects&&view==="split"?"split":"analytics";
    const target=projects&&directory&&view!=="screen" ?
      "#board?tab="+({workspace:"board",tasks:"tasks",roster:"agents"})[view] : "#board";
    if(this.get("display").hidden || directory)history.replaceState(null,"",target);
    this.route();
    if(view==="answer"||view==="last"||view==="agents")this.get("insights").scrollTop=0;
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
        if(event.view==="backlog"){this.backlog?.open();break}
        if(event.view==="voice"){
          history.replaceState(null,"","#voice");
          this.route();
        }else this.open(event.view);
        break;
      case "turn":
        if(!event.acknowledge)this.backlog?.remember(event.text);
        this.live=true;
        this.count=0;
        this.get("screenAgents").replaceChildren();
        this.answer={title:"Ответ Джарвиса",text:""};
        this.result=this.answer;
        this.render();
        break;
      case "display":
        if(!this.live)return;
        if(event.view==="report" && event.report?.kind==="python"){
          this.chart??=new PythonChart(this.get);
          this.get("reportSwitch").hidden=!this.analytics;
          this.showChart(true);
          this.open("analytics");
          this.chart.draw(event.report);
          this.get("insights").scrollTop=0;
          break;
        }
        if(event.view==="report" && this.analytics){
          this.showChart(false);
          this.analytics.receive(event.report);
          this.open("split");
          this.projects.focusProject(event.report.project);
          this.get("insights").scrollTop=0;
          break;
        }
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
    if(this.count===1)this.open("split");
    else this.render();
  }

  render() {
    const $=this.get;
    $("screenEmpty").hidden=!!this.result||!!this.analytics||!!this.count||!!this.chartVisible;
    $("launches").hidden=!this.count;
    $("agentCount").textContent=this.count;
    $("badge").hidden=!this.count;
    $("badge").textContent=this.count;
    $("screenResult").hidden=!this.result;
    $("screenTitle").textContent=this.result?.title||"";
    const text=this.result?.text||"";
    const lines=text.trim().split(/\n+/);
    if(!this.live && lines.length>1 && lines.length<=50 && lines.every((line,i)=>line.startsWith((i+1)+". "))){
      const list=document.createElement("ol");
      for(const line of lines){
        const item=document.createElement("li");
        item.textContent=line.slice(line.indexOf(" ")+1);
        list.append(item);
      }
      $("screenText").replaceChildren(list);
    }else $("screenText").textContent=text;
  }
}
