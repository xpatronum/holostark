import {bind, label, locale, onLanguageChange, t} from "./i18n.js";
import {Backlog} from "./workspace.js";
import {Analytics,PythonChart,inlineReport} from "./analytics.js";
import {renderAnswer} from "./answer.js";

// Match the word boundaries used by commands.words on the server.
const commandWords=text=>text.toLowerCase().replaceAll("ё","е").match(/[\p{L}\p{N}]+/gu)||[];

// The project screen is independent of the assistant and its expanded replies.
export class HoloStar {
  inline = new WeakMap();

  constructor(get) {
    this.get=get;
    window.addEventListener("hashchange",()=>this.route());
    get("showPython").onclick=()=>this.showChart(true);
    get("showSummary").onclick=()=>this.showChart(false);
    onLanguageChange(()=>{this.renderTitle();this.pageTitle()});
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
    if(backlog){
      this.backlog=new Backlog($,token,this.projects);
      this.projects.addTask=run=>this.backlog.open("",run);
    }
    $("boardIdea").hidden=false;
    $("workspaceState").hidden=true;
    this.route();
  }

  showChart(active) {
    this.chartVisible=active;
    this.get("pythonChart").hidden=!active;
    this.get("showPython").setAttribute("aria-pressed",String(active));
    this.get("showSummary").setAttribute("aria-pressed",String(!active));
    this.analytics?.show(!active && !this.get("display").hidden);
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
    const words=commandWords(text), prefix=commandWords(this.wakeName||"");
    if(prefix.length&&prefix.every((word,i)=>word===words[i]))words.splice(0,prefix.length);
    else if(["джарвис","джервис","джарвес","jarvis"].includes(words[0]))words.shift();
    if(["пожалуйста","please"].includes(words[0]))words.shift();
    if(["пожалуйста","please"].includes(words.at(-1)))words.pop();
    return this.shortcuts?.get(words.join(" "));
  }

  pageTitle() {
    document.title="HoloStark · "+(this.inWorkspace ? t("Проекты","Projects") : t("Ассистент","Assistant"));
  }

  route() {
    const $=this.get;
    const target=location.hash || (document.body.dataset.view==="board" ? "#board" : "#voice");
    const workspace=/^#(?:board|workspace)(?:\?|$)/.test(target);
    const report=target==="#report";
    const changed=this.inWorkspace!==workspace;
    this.inWorkspace=workspace;
    this.pageTitle();
    $("workspaceView").hidden=!workspace;
    $("display").hidden=!report;
    $("desk").classList.toggle("presenting",workspace||report);
    $(workspace?"voiceNav":"boardNav").removeAttribute("aria-current");
    $(workspace?"boardNav":"voiceNav").setAttribute("aria-current","page");
    this.projects?.route(workspace);
    this.bindReport();
    this.analytics?.show(report && !this.chartVisible);
    this.render();
    if(changed)this.onWorkspace?.(workspace);
  }

  open(view) {
    if(view==="last")return this.present(this.last||this.answer);
    const tab={workspace:"board",tasks:"tasks",roster:"agents"}[view];
    const directory=view==="screen" || tab;
    const target=directory ? "#board"+(tab ? "?tab="+tab : "") : "#report";
    if(directory)history.pushState(null,"",target);
    else history.replaceState(null,"",target);
    this.route();
    if(!directory)this.get("insights").scrollTop=0;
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
    if(!report || $("display").hidden)return;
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
    this.open("answer");
  }

  // Called on text_done. No streaming update can overwrite the card or its controls.
  attach(message,text=message.textContent) {
    const answer={heading:["Ответ","Reply"],text,report:this.answer?.report};
    const show=document.createElement("button");
    show.className="present";
    label(show,"Развернуть","Expand");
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
    // A reply, launch or voice command arriving late must never replace the board.
    if(this.inWorkspace && event.type==="navigate")return;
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
        if(!this.inWorkspace)this.open("answer");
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
    if(!this.inWorkspace && this.projects && event.run){
      history.pushState(null,"","#board?run="+encodeURIComponent(event.run));
      this.route();
    } else if(!this.inWorkspace && this.count===1)this.open("agents");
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
