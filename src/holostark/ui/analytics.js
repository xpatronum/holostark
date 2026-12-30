import {label, locale, onLanguageChange, t} from "./i18n.js";
import {renderAnswer} from "./answer.js";

// Plotly is supplied by the installed Python package, loaded only on first use.
let library;
function plotly() {
  if (!library) library = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "/assets/plotly.min.js";
    script.onload = () => resolve(window.Plotly);
    script.onerror = () => { library = null; script.remove(); reject(Error()); };
    document.head.append(script);
  });
  return library;
}

const states = new Map([
  ["working",["В работе","In progress","ice"]], ["queued",["В очереди","Queued","amber"]],
  ["blocked",["Перепроверка","Needs review","blocked"]], ["done",["Готово","Done","green"]],
  ["stopped",["Остановлено","Stopped","stopped"]],
]);
function state(key) {
  const [ru,en,color] = states.get(key) || ["Другие","Other","soft"];
  return [t(ru,en),color];
}
const metricName = key => key==="agents"?t("Агенты","Agents"):t("Задачи","Tasks");
const emptyMetric = key => key==="agents"?t("Пока нет агентов","No agents yet"):t("Пока нет задач","No tasks yet");
const sampleTime = report => new Date(report.sampled_ms).toLocaleTimeString(locale(),{hourCycle:"h23"});
const total = counts => Object.values(counts).reduce((sum,n) => sum+n,0);
const config = {displayModeBar:false, displaylogo:false, scrollZoom:false, showTips:false};
// Titles come from projects. Plotly accepts markup, so use only escaped tick text.
function tick(title) {
  const label = title.length > 19 ? title.slice(0,18)+"…" : title;
  return label.replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll("$","&#36;");
}

function boardStats(report) {
  return [
    [metricName("tasks"),total(report.tasks)],
    [t("Выполнено","Completed"),report.completed_percent===null?"—":report.completed_percent.toLocaleString(locale())+"%"],
    [metricName("agents"),total(report.agents)], [t("В работе","In progress"),report.agents.working||0]
  ];
}

export class Analytics {
  metric = "tasks";
  projects = new Map();

  constructor(get,token) {
    this.get = get;
    this.token = token;
    get("refreshReport").onclick = () => this.refresh();
    get("reportProject").onchange = () => this.filter(get("reportProject").value);
    get("taskMetric").onclick = () => this.select("tasks");
    get("agentMetric").onclick = () => this.select("agents");
    onLanguageChange(() => {
      if (this.report && this.visible) this.render();
    });
    new ResizeObserver(() => {
      if (!this.visible || !window.Plotly || get("plots").hidden) return;
      for (const id of ["statusPlot","projectPlot"]) {
        const plot = get(id);
        if (plot.data && plot.clientWidth) window.Plotly.Plots.resize(plot);
      }
    }).observe(get("insights"));
  }

  show(visible) {
    this.visible = visible;
    this.get("analytics").hidden = !visible;
    if (!visible) return;
    if (this.report) this.render();
    else if (!this.pending) this.refresh();
  }

  clear() {
    this.pending?.abort();
    this.pending = this.report = null;
    this.get("reportProject").value = "";
    this.get("numbers").hidden = this.get("plots").hidden = true;
    label(this.get("reportState"),"","");
  }

  filter(id) {
    this.get("reportProject").value = id;
    this.onProject?.(id);
    return this.refresh();
  }

  async refresh() {
    const $ = this.get, project = $("reportProject").value;
    this.clear();
    $("reportProject").value = project;
    const request = this.pending = new AbortController();
    label($("reportState"),"Считаю показатели…","Calculating metrics…");
    try {
      const response = await fetch("/api/board/report?project="+encodeURIComponent(project),{
        headers:{"X-Voice-Token":this.token},signal:request.signal
      });
      if (!response.ok) throw Error();
      const report = await response.json();
      if (!request.signal.aborted) this.receive(report);
    } catch {
      if (request.signal.aborted) return;
      this.pending = null;
      label($("reportState"),"Не удалось получить сводку. Обновите данные.","Couldn’t load the summary. Refresh to try again.");
    }
  }

  receive(report) {
    this.pending?.abort();
    this.pending = null;
    this.report = report;
    this.options(report.projects,!report.project);
    this.get("reportProject").value = report.project;
    this.select(report.metric || this.metric);
  }

  options(projects,reset=true) {
    const select = this.get("reportProject");
    const value = select.value;
    if (reset) this.projects.clear();
    for (const p of projects) this.projects.set(p.id,p.title);
    select.replaceChildren(label(new Option("",""),"Все проекты","All projects"));
    for (const [id,title] of this.projects) select.add(new Option(title,id));
    select.value = value;
  }

  select(metric) {
    this.metric = metric;
    this.get("taskMetric").setAttribute("aria-pressed",String(metric==="tasks"));
    this.get("agentMetric").setAttribute("aria-pressed",String(metric==="agents"));
    if (this.report && this.visible) this.render();
  }

  async render() {
    const $ = this.get, report = this.report, metric = this.metric;
    const counts = report[metric], n = total(counts);
    const language = locale();
    $("reportState").textContent = t("Снимок в ","As of ")+sampleTime(report)+t(" · Каналов "," · Channels ")+report.channels;
    if (report.usage?.measured) {
      const {input_tokens,output_tokens,measured,executions} = report.usage;
      $("reportState").textContent += t(" · Токенов "," · Tokens ") + (input_tokens + output_tokens).toLocaleString(language) +
        t(" · Учтено запусков "," · Runs measured ") + measured + t(" из "," of ") + executions;
    }
    $("numbers").hidden = false;
    $("numbers").replaceChildren(...boardStats(report).map(([label,value]) => {
      const card = document.createElement("div"), count = document.createElement("strong");
      count.textContent = value.toLocaleString(language);
      card.append(label,count);
      return card;
    }));
    $("plots").hidden = !n;
    if (!n) {
      $("reportState").textContent += " · "+emptyMetric(metric);
      return;
    }
    const style = getComputedStyle($("plots"));
    const theme = name => style.getPropertyValue("--"+name).trim();
    const layout = {
      paper_bgcolor:"transparent", plot_bgcolor:"transparent", showlegend:false,
      font:{family:theme("sans"),size:12,color:theme("text")},
      hoverlabel:{bgcolor:theme("selected"),font:{color:theme("bright")}}
    };
    const keys = [...new Set([...states.keys(),...Object.keys(counts)])].filter(k => counts[k]);
    const segments = keys.map(k => {
      const [label,color] = state(k);
      return {key:k,label,color:theme(color),value:counts[k]};
    });
    const name = metricName(metric);
    $("statusHeading").textContent = name+t(" по статусам"," by status");
    $("projectHeading").textContent = report.project ? report.title : name+t(" по проектам"," by project");
    const rows = report.projects.filter(p => total(p[metric])).sort((a,b) => total(b[metric])-total(a[metric]));
    const ids = rows.map((_,i) => String(i));
    const bars = segments.map(s => ({
      type:"bar",orientation:"h",name:s.label,marker:{color:s.color},
      x:rows.map(p => p[metric][s.key]||0),y:ids,
      hovertemplate:s.label+" · %{x}<extra></extra>"
    }));
    const pie = {
      type:"pie",hole:.74,sort:false,direction:"clockwise",textinfo:"none",showlegend:true,
      labels:segments.map(s => s.label+" · "+s.value), values:segments.map(s => s.value),
      marker:{colors:segments.map(s => s.color),line:{width:2,color:theme("surface")}},
      hovertemplate:"%{label} (%{percent})<extra></extra>"
    };
    try {
      const Plotly = await plotly();
      if (!this.visible || report!==this.report || metric!==this.metric || language!==locale()) return;
      await Promise.all([
        Plotly.react($("statusPlot"),[pie],{
          ...layout,showlegend:true,height:240,margin:{t:5,r:10,b:5,l:10},
          legend:{orientation:"h",x:.5,xanchor:"center",y:-.05,itemclick:false,itemdoubleclick:false},
          annotations:[{text:String(n),showarrow:false,x:.5,y:.5,xref:"paper",yref:"paper",font:{size:29,color:theme("bright")}}]
        },config),
        Plotly.react($("projectPlot"),bars,{
          ...layout,barmode:"stack",bargap:.42,height:Math.max(150,rows.length*32+46),
          margin:{t:5,r:18,b:28,l:18},
          xaxis:{rangemode:"tozero",gridcolor:theme("rule"),zeroline:false,dtick:Math.max(1,Math.ceil(total(rows[0][metric])/6)),fixedrange:true},
          yaxis:{type:"category",autorange:"reversed",tickvals:ids,ticktext:rows.map(p => tick(p.title)+"  "),automargin:true,fixedrange:true}
        },config)
      ]);
      const plot = $("projectPlot");
      plot.removeAllListeners("plotly_click");
      plot.on("plotly_click",event => {
        const row = rows[event.points[0]?.pointIndex];
        if (row) this.filter(report.project ? "" : row.id);
      });
    } catch {
      if (report!==this.report || metric!==this.metric || language!==locale()) return;
      $("plots").hidden = true;
      $("reportState").textContent = t("Графики недоступны. ","Charts unavailable. ")+segments.map(s => s.label+" · "+s.value).join(", ");
    }
  }
}

// The worker supplies only validated chart data. Layout and interaction stay local.
function plain(value) {
  return typeof value === "string" ? value.replaceAll("&","&amp;").replaceAll("<","&lt;")
    .replaceAll(">","&gt;").replaceAll("$","&#36;") : value;
}

export async function reportChart(plot, chart) {
  const Plotly = await plotly();
  if (!plot.isConnected) return;
  const css = getComputedStyle(plot);
  const color = key => css.getPropertyValue("--"+key).trim();
  const traces = chart.series.map(series=>({
    ...(chart.type==="line" ? {type:"scatter",mode:"lines+markers"} : {type:"bar"}),
    x:chart.labels.map(plain),y:series.values,name:plain(series.name)
  }));
  await Plotly.newPlot(plot,traces,{
    height:240,margin:{t:15,b:46,r:14,l:50},paper_bgcolor:"transparent",plot_bgcolor:"transparent",
    colorway:["ice","amber","blocked","green"].map(color).concat(["#aea4fc","#88b5ec"]),
    font:{family:color("sans"),color:color("text")},
    xaxis:{automargin:true,gridcolor:color("rule")},
    yaxis:{automargin:true,gridcolor:color("rule"),title:{text:plain(chart.unit)}},
    legend:{orientation:"h"}
  },{...config,staticPlot:true});
}

export class PythonChart {
  constructor(get, compact=false) {
    this.get = get;
    this.compact = compact;
    if (!compact) onLanguageChange(() => {
      if (!this.current) return;
      if (!this.current.figure.layout.title.text) get("pythonTitle").textContent = t("Результат расчёта","Calculation result");
      if (this.withStats) seriesStats(this.stats,this.current.figure);
    });
    const plot = get("pythonPlot");
    this.resize = new ResizeObserver(() => {
      if (plot.data && plot.clientWidth) window.Plotly.Plots.resize(plot);
    });
    this.resize.observe(plot);
  }

  release() {
    this.current = null;
    const plot = this.get("pythonPlot");
    if (plot.data) window.Plotly.purge(plot);
  }

  clear() {
    this.release();
    this.stats?.replaceChildren();
    this.get("pythonChart").hidden = true;
    this.get("pythonTitle").textContent = this.get("pythonSource").textContent = "";
  }

  async draw(report,withStats=false) {
    const $ = this.get, plot = $("pythonPlot");
    this.current = report;
    this.withStats = withStats;
    const {data,layout} = report.figure;
    $("pythonChart").hidden = false;
    this.stats?.replaceChildren();
    if(withStats){
      if(!this.stats){
        this.stats=element("div",null,"inline-summary");
        $("pythonChart").append(this.stats);
      }
      seriesStats(this.stats,report.figure);
    }
    renderAnswer($("pythonTitle"),layout.title.text || t("Результат расчёта","Calculation result"));
    $("pythonSource").textContent = report.source;
    $("pythonSource").hidden = !report.source;
    $("pythonError").hidden = true;
    plot.hidden = false;
    try {
      const Plotly = await plotly();
      if (report !== this.current) return;
      const css = getComputedStyle(plot);
      const color = key => css.getPropertyValue("--" + key).trim();
      const axis = a => ({title:{text:plain(a.title.text)},automargin:true,
        gridcolor:color("rule"),zerolinecolor:color("outline")});
      const traces = data.map(series => {
        const row = {type:series.type,name:plain(series.name)};
        if (series.type === "pie") return {...row, labels:series.labels.map(plain),values:series.values};
        if (series.type === "scatter") {
          row.mode = series.mode;
          row.line = {width:2.5, ...series.line};
        }
        // Plotly treats a present but undefined marker as an invalid nested object.
        if (series.marker) row.marker = {...series.marker};
        return {...row,x:series.x.map(plain),y:series.y};
      });
      const xaxis = axis(layout.xaxis);
      const x = traces.flatMap(t=>t.x || []);
      if (x.length && x.length<=100 && x.every(Number.isSafeInteger) && Math.max(...x)-Math.min(...x)<=8)
        xaxis.dtick=1;
      await Plotly.react(plot,traces,{
        paper_bgcolor:"transparent",plot_bgcolor:"transparent",
        colorway:["ice","amber","blocked","green"].map(color).concat(["#aea4fc","#88b5ec"]),
        font:{family:color("sans"),color:color("text")},margin:this.compact?{t:24,r:16,b:32,l:36}:{t:46,r:24,b:45,l:48},
        xaxis,yaxis:axis(layout.yaxis),
        shapes:(layout.shapes || []).map(s=>({...s,layer:"below",line:s.type==="rect"?{width:0}:{...s.line}})),
        legend:{orientation:"h",y:-.18},hoverlabel:{bgcolor:color("selected")},
        annotations:layout.annotations.map(a=>({x:plain(a.x),y:plain(a.y),xref:a.xref,yref:a.yref,text:plain(a.text),
          bgcolor:color("selected"),font:{...a.font},arrowcolor:a.arrowcolor||color("soft"),borderpad:5,ay:-32,ax:0}))
      },{...config,doubleClick:"reset",responsive:!this.compact});
    } catch {
      if (report !== this.current) return;
      plot.hidden = true;
      $("pythonError").hidden = false;
    }
  }
}

function element(tag, label, style) {
  const node=document.createElement(tag);
  if(label!=null)node.textContent=label;
  if(style)node.className=style;
  return node;
}

function numbers(container, stats) {
  const row=element("div",null,"inline-stats");
  for(const [label,value] of stats){
    const metric=element("div",label);
    metric.append(element("strong",value));
    row.append(metric);
  }
  container.append(row);
}

// Python's validated traces can have different units, missing values or pie slices.
// Never combine separate series or treat a missing value as zero.
function seriesStats(summary, figure) {
  summary.replaceChildren();
  const format=new Intl.NumberFormat(locale(),{maximumSignificantDigits:6});
  figure.data.forEach((series,i)=>{
    const values=(series.y||series.values).filter(Number.isFinite);
    const unit=series.type==="pie"?"":figure.layout.yaxis.title.text;
    const label=[...new Set([series.name,unit].filter(Boolean))].join(" · ");
    if(label || figure.data.length>1)summary.append(element("strong",label||t("Ряд ","Series ")+(i+1)));
    if(!values.length){
      summary.append(element("div",t("Нет числовых значений","No numeric values")));
      return;
    }
    const mean=values.reduce((sum,n)=>sum+n/values.length,0);
    numbers(summary,[
      [t("Среднее","Mean"),format.format(mean)],
      [t("Минимум","Minimum"),format.format(Math.min(...values))],
      [t("Максимум","Maximum"),format.format(Math.max(...values))]
    ]);
  });
}

function boardPreview(report,graph,summary) {
  const counts=report[report.metric||"tasks"],n=total(counts);
  graph.replaceChildren();
  summary.replaceChildren();
  if(!n)graph.textContent=emptyMetric(report.metric);
  for(const [key,value] of Object.entries(counts)){
    if(!value)continue;
    const [label,color]=state(key);
    const row=element("div",null,"inline-bar");
    const bar=element("progress");
    bar.max=n;
    bar.value=value;
    bar.setAttribute("aria-label",label);
    bar.style.accentColor="var(--"+color+")";
    row.append(element("span",label),bar,element("strong",value));
    graph.append(row);
  }
  numbers(summary,boardStats(report));
}

export function inlineReport(message,report,show,onPresent) {
  const card=element("section",null,"inline-report");
  const head=element("div",null,"inline-heading");
  const title=element("strong");
  const switches=element("div",null,"inline-switch");
  switches.setAttribute("role","group");
  label(switches,"Вид отчёта","Report view","aria-label");
  const plotButton=label(element("button"),"График","Chart");
  const statsButton=label(element("button"),"Отчёт","Report");
  const graph=element("div"), summary=element("div",null,"inline-summary");
  const foot=element("div",null,"inline-foot"), source=element("span");
  switches.append(plotButton,statsButton);
  head.append(title,switches);
  foot.append(source,show);
  card.append(head,graph,summary,foot);
  message.append(card);

  function select(stats) {
    graph.hidden=stats;
    summary.hidden=!stats;
    plotButton.setAttribute("aria-pressed",String(!stats));
    statsButton.setAttribute("aria-pressed",String(stats));
  }
  show.onclick=()=>onPresent(!summary.hidden);
  plotButton.onclick=()=>select(false);
  statsButton.onclick=()=>select(true);
  select(false);

  if(report.kind!=="python"){
    const render=()=>{
      const project=report.project?report.title:t("Все проекты","All projects");
      title.textContent=metricName(report.metric)+" · "+project;
      source.textContent="HoloStark · "+sampleTime(report);
      boardPreview(report,graph,summary);
    };
    render();
    return onLanguageChange(render);
  }

  if(report.figure.layout.title.text)renderAnswer(title,report.figure.layout.title.text);
  else label(title,"Результат расчёта","Calculation result");
  source.textContent=report.source;
  seriesStats(summary,report.figure);
  const off=onLanguageChange(()=>seriesStats(summary,report.figure));
  const plot=element("div",null,"plot");
  const error=label(element("div"),"График недоступен. Откройте «Отчёт».","Chart unavailable. Open the report.");
  error.hidden=true;
  graph.append(plot,error);
  const nodes={pythonChart:card,pythonTitle:title,pythonPlot:plot,pythonSource:source,pythonError:error};
  const chart=new PythonChart(key=>nodes[key],true);
  // Only keep Plotly instances for visible cards, not the entire chat history.
  const visible=new IntersectionObserver(entries=>{
    if(entries.at(-1).isIntersecting && card.isConnected)chart.draw(report);
    else chart.release();
  });
  visible.observe(graph);
  return ()=>{
    off();
    visible.disconnect();
    chart.resize.disconnect();
    chart.release();
  };
}
