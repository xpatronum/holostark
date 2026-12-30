import {bind, label, locale, onLanguageChange, t} from "./i18n.js";
import {Backlog} from "./workspace.js";
import {Analytics,PythonChart,inlineReport} from "./analytics.js";
import {renderAnswer} from "./answer.js";

// One dialogue connection, two independently resizable views.
export class HoloStar {
  mode = "analytics";
  inline = new WeakMap();

  constructor(get) {
    this.get=get;
    for(const mode of ["projects","split","analytics"]) get(mode+"View").onclick=()=>this.select(mode);
    window.addEventListener("hashchange",()=>this.route());
    get("showPython").onclick=()=>this.showChart(true);
    get("showSummary").onclick=()=>this.showChart(false);
    onLanguageChange(()=>this.renderTitle());
    this.reset();
    this.route();
  }

  async enableWorkspace(token,backlog,native,controls,collaboration,monitors,localAgents) {
    const $=this.get;
    // Static assets can be updated while the previous console process still serves requests.
    const [{ProjectBoard},{MonitorPanel}]=await Promise.all([
      import("./holostar.js"), monitors ? import("./monitors.js").catch(()=>({})) : {}
    ]);
    this.projects=new ProjectBoard($,token,native,controls,collaboration,MonitorPanel,localAgents);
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
    this.boundReport=null;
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
    this.bindReport();
    this.analytics?.show(visible && this.mode!=="projects" && !this.chartVisible);
    for(const key of ["projects","split","analytics"])
      $(key+"View").setAttribute("aria-pressed",String(this.mode===key));
    this.render();
  }

  open(view) {
    if(view==="last")return this.present(this.last||this.answer);
    const projects=this.projects;
    const directory=["workspace","tasks","roster","screen"].includes(view);
    this.mode=projects&&directory?"projects":projects&&view==="split"?"split":"analytics";
    const target=projects&&directory&&view!=="screen" ?
      "#board?tab="+({workspace:"board",tasks:"tasks",roster:"agents"})[view] : "#board";
    if(this.get("display").hidden || directory)history.replaceState(null,"",target);
    this.route();
    if(view==="answer"||view==="agents")this.get("insights").scrollTop=0;
  }

  // The screen can open long after the report arrived, or while another
  // answer is streaming. Only mount the selected answer's snapshot.
  bindReport() {
    const report=this.result?.report;
    if(this.boundReport===report)return;
    const $=this.get;
    if(this.boundReport){
      if(this.boundReport.kind==="python"){
        this.chart.clear();
        $("reportSwitch").hidden=true;
        this.chartVisible=false;
      }else if(this.analytics?.report===this.boundReport){
        // Keep any independent refresh/filter the user selected afterwards.
        this.analytics.clear();
      }
      this.boundReport=undefined;
    }
    if(!report || $("display").hidden || this.mode==="projects")return;
    if(report.kind==="python"){
      this.chart??=new PythonChart($);
      $("reportSwitch").hidden=!this.analytics;
      this.showChart(true);
      this.chart.draw(report,this.result.withStats);
    }else if(this.analytics){
      this.analytics.receive(report);
      this.showChart(false);
    }
    this.boundReport=report;
  }

  present(answer,withStats=false) {
    this.result=withStats?{...answer,withStats}:answer;
    // Explicit presentation restores this snapshot even after a manual filter.
    if(answer?.report===this.boundReport)this.boundReport=undefined;
    const report=answer?.report;
    const board=report && report.kind!=="python" && this.analytics;
    this.open(board?"split":"answer");
    if(board)this.projects.focusProject(report.project);
  }

  // Called on text_done. No streaming update can overwrite the card or its controls.
  attach(message,text=message.textContent) {
    const answer={heading:["Ответ","Reply"],text,report:this.answer?.report};
    const show=document.createElement("button");
    show.className="present";
    label(show,"На экран","Show on screen");
    if(answer.report){
      const release=inlineReport(message,answer.report,show,stats=>this.present(answer,stats));
      if(release)this.inline.set(message,release);
    }else{
      show.onclick=()=>this.present(answer);
      message.append(show);
    }
  }

  detach(message) {
    this.inline.get(message)?.();
    this.inline.delete(message);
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
        this.answer={heading:["Ответ Джарвиса","Jarvis’s reply"],text:""};
        this.result=this.answer;
        this.bindReport();
        this.render();
        break;
      case "display":
        if(!this.live)return;
        if(event.view==="report"){
          // A tool can revise its chart during the turn. Keep the final snapshot
          // with this answer, independent of subsequent tool calls and navigation.
          if(event.report?.kind==="python" || this.analytics){
            this.answer.report=event.report;
            // Explicit screen requests already opened the display via "answer".
            if(!this.get("display").hidden)this.present(this.answer);
          }
          break;
        }
        this.result=event.view==="card"?{title:event.title,text:event.text}:this.answer;
        this.open("answer");
        break;
      case "activity":
        if(this.live && event.stage==="subagent_started")this.agent(event);
        break;
      case "delta":
        if(!this.live)return;
        this.answer.text+=event.text;
        if(this.result===this.answer&&!this.get("display").hidden)
          renderAnswer(this.get("screenText"),this.answer.text,true);
        break;
      case "text_done":
        this.last=this.answer;
        this.live=false;
        this.render();
        break;
      case "done":
      case "cancelled":
      case "error":
        if(this.live && this.result===this.answer){
          this.result=this.last;
          this.bindReport();
        }
        this.answer=null;
        this.live=false;
        this.render();
        break;
    }
  }

  agent(event={}) {
    const $=this.get, list=$("screenAgents");
    const row=document.createElement("li");
    const name=document.createElement("strong"), stamp=document.createElement("time");
    this.count++;
    const now=new Date(), id=String(this.count).padStart(2,"0");
    if(event.title)name.textContent=event.title;
    else label(name,"Агент "+id,"Agent "+id);
    bind(stamp,()=>now.toLocaleTimeString(locale(),{hourCycle:"h23"}));
    row.append(name,label(document.createElement("span"),"Запуск подтверждён","Run confirmed"),stamp);
    list.prepend(row);
    if(list.childElementCount>50)list.lastElementChild.remove();
    if(this.projects && event.run){
      history.replaceState(null,"","#board?run="+encodeURIComponent(event.run));
      this.mode="projects";
      this.route();
    } else if(this.count===1)this.open("split");
    else this.render();
  }

  renderTitle() {
    const {heading,title}=this.result||{};
    renderAnswer(this.get("screenTitle"),heading?t(...heading):title||"");
  }

  render() {
    const $=this.get;
    $("screenEmpty").hidden=!!this.result||!!this.analytics||!!this.count||!!this.chartVisible;
    $("launches").hidden=!this.count;
    $("agentCount").textContent=this.count;
    $("badge").hidden=!this.count;
    $("badge").textContent=this.count;
    $("screenResult").hidden=!this.result;
    this.renderTitle();
    const text=this.result?.text||"";
    const lines=text.trim().split(/\n+/);
    if(!this.live && lines.length>1 && lines.length<=50 && lines.every((line,i)=>line.startsWith((i+1)+". "))){
      const list=document.createElement("ol");
      for(const line of lines){
        const item=document.createElement("li");
        renderAnswer(item,line.slice(line.indexOf(" ")+1));
        list.append(item);
      }
      $("screenText").replaceChildren(list);
    }else renderAnswer($("screenText"),text,this.live&&this.result===this.answer);
  }
}
