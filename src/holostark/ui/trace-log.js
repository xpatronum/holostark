import {t} from "./i18n.js";
import {el,options} from "./board-view.js";
import {tokens} from "./activity.js";
import {button,clock,duration,n,paint,press,timeline,usageTable} from "./trace-timeline.js";

const pageSize = 10;
const tabs = () => ({
  calls:t(
    ["Вызовы","Инструмент","Время","Искать по инструменту, действию или статусу",
      "«Ответ получен» подтверждает возврат результата. Нажмите на строку, чтобы увидеть статус, время и ID вызова."],
    ["Calls","Tool","Time","Search by tool, action or status",
      "“Result received” means the tool returned a result. Select a row for status, timing and call ID."]),
  links:t(
    ["Связи","Действие","Кому","Искать отправителя или получателя",
      "Показаны запуски дочерних агентов и отправка сообщений. Прочтение и выполнение требуют отдельного подтверждения."],
    ["Links","Action","To","Search by sender or recipient",
      "Links show child runs and outgoing messages. Reading a message or acting on it requires separate confirmation."]),
  patches:t(
    ["Правки","Файлы","Всего","Искать по имени файла",
      "Каждая запись соответствует одной попытке применить правку. Скрытые пути учтены в количестве."],
    ["Edits","Files","Total","Search by filename",
      "Each row is one attempt to apply an edit. Counts include hidden paths."]),
  models:t(
    ["Токены","Модель","Токены","Искать модель или агента",
      "Одна строка соответствует одному ответу модели. Отдельный ответ может включать несколько вызовов инструментов."],
    ["Tokens","Model","Tokens","Search by model or agent",
      "Each row represents one model response, which may include multiple tool calls."]),
  contexts:t(
    ["Контекст","Событие","","Искать агента","Сжатие контекста отмечено по журналу источника."],
    ["Context","Event","","Search by agent","Context compaction events come from the source log."])
});
const outcomes = {
  received:["Ответ получен","Result received"], ok:["Успешно","Success"], error:["Ошибка","Error"],
  cancelled:["Отменено","Canceled"], denied:["Отказано","Denied"]
};
const relation = row => row.relation === "spawn" ? t("Запуск","Spawn") : t("Сообщение","Message");
const outcome = row => outcomes[row.outcome] ? t(...outcomes[row.outcome]) :
  row.owner.active ? t("Ожидает ответа","Awaiting result") : t("Ответ не записан","No result recorded");
const totalFiles = row => row.files.length + (row.hidden_files || 0);
const stamp = ts => clock(ts) + t(",",".") + String(ts%1000).padStart(3,"0");
const target = row => row.to?.agent || row.target;
const problem = row => !row.start || !row.end || !["ok","received"].includes(row.outcome);

function callStatus(row) {
  if (!row.start) return t("Без начала","No start");
  if (!row.end) return row.owner.active ? t("Ожидание","Waiting") : t("Без ответа","No result");
  if (problem(row)) return outcome(row);
  return duration(row.duration);
}

function describe(tab,row) {
  switch (tab) {
    case "calls": {
      const label = row.start?.label || row.end?.label;
      const tool = row.start?.tool || t("Начало не записано","No start recorded");
      const title = row.link ? relation(row.link) + " → " + target(row.link) : label || tool;
      // Status searches survive a language switch, including a pinned result.
      const aliases = outcomes[row.outcome] || [outcome(row)];
      return [title,callStatus(row),[tool,label,row.end?.label,...aliases,row.link?.target],problem(row)];
    }
    case "links": return [relation(row),row.to?.short || row.target,[row.target]];
    case "patches": return [row.files[0] || t("Пути скрыты","Paths hidden"),n(totalFiles(row)),row.files,row.outcome === "error"];
    case "models": return [row.model || row.owner.model || t("Ответ модели","Model response"),tokens(row.usage),[]];
    case "contexts": return [t("Сжатие контекста","Context compaction"),"",[]];
  }
}

function detail(tab,row,show) {
  const panel = el("div");
  const title = describe(tab,row)[0];
  const by = paint(el("div",row.owner.agent,"eyebrow"),row.owner);
  panel.append(by,el("h3",title),el("small",row.owner.title));
  const fields = el("dl");
  const add = (name,val) => fields.append(el("dt",name),el("dd",val));
  const at = (name,ts) => add(name,ts == null ? "—" : stamp(ts));
  if (tab === "calls") {
    add(t("Инструмент","Tool"),row.start?.tool || "—");
    add(t("Статус","Status"),outcome(row));
    at(t("Начало","Start"),row.start?.ts);
    at(t("Ответ","Result"),row.end?.ts);
    if (row.start && !row.end && row.owner.active) add(t("Ждём ответ","Waiting for result"),duration(Math.max(0,Date.now()-row.ts)));
    else add(t("Длительность","Duration"),duration(row.duration));
    if (row.end?.exit_code != null) add(t("Код выхода","Exit code"),row.end.exit_code);
    if (row.end?.label && row.end.label !== title) add(t("Итог","Outcome"),row.end.label);
    if (row.link) add(t("Получатель","Recipient"),target(row.link));
  } else {
    at(t("Время","Time"),row.ts);
    if (tab === "links") {
      add(t("Кому","To"),target(row));
      if (row.to) add(t("Задача","Task"),row.to.title);
      if (row.lateral) add(t("Связь","Link"),t("Между исполнителями","Between peers"));
    } else if (tab === "patches") {
      add(t("Статус","Status"),outcome(row));
      add(t("Всего файлов","Total files"),n(totalFiles(row)));
      if (row.hidden_files) add(t("Скрыто путей","Hidden paths"),n(row.hidden_files));
    } else if (tab === "models") {
      add(t("Вход","Input"),n(row.usage.input_tokens));
      add(t("Из кэша","Cached"),n(row.usage.cached_input_tokens));
      add(t("Выход","Output"),n(row.usage.output_tokens));
      add(t("На рассуждения","Reasoning"),n(row.usage.reasoning_output_tokens));
      add(t("Всего","Total"),tokens(row.usage));
    }
  }
  panel.append(fields);
  if (row.files?.length) {
    const list = el("ul",null,"paths");
    for (const file of row.files) list.append(el("li",file));
    panel.append(list);
  }
  const note = el("div",null,"detailNote");
  note.append(el("div",tab === "calls" || tab === "links" ? t("ID вызова","Call ID") : t("ID шага","Step ID")),el("code",row.span_id));
  panel.append(note,button(t("Ход работы агента →","Agent run details →"),() => show(row.owner),"textbtn"));
  if (row.to) {
    const targetLink = button(t("Перейти к получателю →","View recipient →"),() => show(row.to),"textbtn");
    panel.append(el("br"),targetLink);
  }
  return panel;
}

export class TraceLog {
  state = {tab:"calls",agent:"",page:0,zoom:false,lateral:false,problems:false};

  constructor($,show,signal) {
    this.$ = $;
    this.show = show;
    $("query").oninput = $("order").onchange = $("tool").onchange = () => this.resetPage();
    $("agent").onchange = () => this.filter($("agent").value);
    $("clear").onclick = () => this.setTab(this.state.tab,true);
    $("direct").onclick = () => {
      this.setTab("links",true,true);
      $("journal").scrollIntoView();
    };
    $("closeDetail").onclick = () => this.hideDetail();
    for (const id of ["lateral","problems"]) $(id).onclick = () => {
      this.state[id] = !this.state[id];
      this.resetPage();
    };
    for (const [id,delta] of [["prev",-1],["next",1]]) $(id).onclick = () => {
      this.resetPage(this.state.page+delta);
      $("journal").scrollIntoView();
    };
    for (const id of ["whole","zoom"]) $(id).onclick = () => {
      this.state.zoom = id === "zoom";
      this.draw();
    };
    const observer = new ResizeObserver(() => this.draw());
    observer.observe($("overview"));
    signal.addEventListener("abort",() => observer.disconnect(),{once:true});
    $("detail").getRootNode().addEventListener("keydown",event => {
      if (event.key === "Escape" && $("detail").classList.contains("show")) {
        event.preventDefault();
        this.hideDetail();
      }
    },{signal});
  }

  update(trace,focus) {
    this.trace = trace;
    const {$,state} = this;
    if (focus && focus !== trace.root.execution && trace.byId.has(focus)) state.agent = focus;
    const agents = trace.agents.map(a => [a.execution,a.short + " · " + a.title]);
    options($("agent"),[["",t("Все агенты","All agents")],...agents],state.agent);
    const labels = tabs();
    const visible = Object.keys(labels).filter(key => key === "calls" || key === "models" || trace[key].length);
    $("tabs").replaceChildren(...visible.map(key => {
      const part = button(labels[key][0],() => this.setTab(key));
      part.dataset.tab = key;
      part.append(el("sup",n(trace[key].length)));
      return part;
    }));
    $("breakdown").replaceChildren(usageTable(trace,id => this.filter(id)),
      el("p",t("Итоги по всем запускам. Кэш входит во входные токены, рассуждения входят в выходные.",
        "Totals cover all runs. Input includes cached tokens. Output includes reasoning tokens.")));
    if (!$("order").options.length) this.setTab("calls");
    else this.render();
  }

  setTab(tab,clear = false,lateral = false) {
    const {$,state} = this;
    Object.assign(state,{tab,lateral,problems:false});
    if (clear) state.agent = $("agent").value = "";
    $("query").value = "";
    $("tool").value = "";
    const order = [["recent",() => t("Сначала новые","Newest first")],["oldest",() => t("Сначала ранние","Oldest first")]];
    if (tab === "calls") order.push(["long",() => t("Сначала долгие","Longest first")]);
    if (tab === "models") order.push(["cost",() => t("Больше токенов","Most tokens")]);
    options($("order"),order,"recent");
    this.resetPage();
  }

  filter(id) {
    this.state.agent = this.$("agent").value = id;
    this.resetPage();
  }

  draw() {
    if (this.trace) timeline(this.$,this.trace,this.state,id => this.filter(id === this.state.agent ? "" : id));
  }

  hideDetail() {
    this.$("detail").classList.remove("show");
  }

  resetPage(page = 0) {
    this.state.page = page;
    this.state.selected = null;
    this.state.pinned = false;
    this.hideDetail();
    this.render();
  }

  render() {
    const {$,state,trace} = this;
    const {tab,agent,lateral,problems} = state;
    const [,action,value,placeholder,hint] = tabs()[tab];
    for (const node of $("tabs").children) press(node,node.dataset.tab === tab);
    $("breakdown").hidden = tab !== "models";
    $("lateral").hidden = tab !== "links" || !trace.links.some(row => row.lateral);
    $("problems").hidden = tab !== "calls" || !trace.calls.some(problem);
    press($("lateral"),lateral);
    press($("problems"),problems);
    $("journal").dataset.view = tab;
    const sender = tab === "links" ? t("От кого","From") : t("Агент","Agent");
    $("columns").replaceChildren(...[t("Местное","Local"),sender,action,value].map(text => el("span",text)));
    $("query").placeholder = placeholder;
    $("hint").textContent = hint;
    const query = $("query").value.trim().toLowerCase();
    const tools = new Map();
    if (tab === "calls") {
      for (const call of trace.calls) {
        if (!call.start || agent && call.execution !== agent) continue;
        const key = call.start.tool;
        tools.set(key,(tools.get(key) || 0) + 1);
      }
    }
    const choices = [...tools].sort((a,b) => b[1]-a[1]).map(([key,count]) => [key,key + " · " + n(count)]);
    options($("tool"),[["",t("Все инструменты","All tools")],...choices],$("tool").value);
    $("tool").hidden = tools.size < 2;
    const tool = $("tool").value;
    $("clear").hidden = !query && !agent && !tool && !lateral && !problems;
    const rows = trace[tab].filter(row => {
      if (agent && row.execution !== agent || lateral && !row.lateral || problems && !problem(row) ||
          tool && row.start?.tool !== tool) return false;
      if (!query) return true;
      const [title,,extras] = describe(tab,row);
      return [row.owner.agent,row.owner.title,title,row.span_id,...extras].join(" ").toLowerCase().includes(query);
    });
    const usage = row => row.usage.input_tokens + row.usage.output_tokens;
    switch ($("order").value) {
      case "long": rows.sort((a,b) => (b.duration ?? -1) - (a.duration ?? -1)); break;
      case "cost": rows.sort((a,b) => usage(b) - usage(a)); break;
      case "recent": rows.reverse(); break;
    }
    const selected = state.pinned ? rows.findIndex(row => row.id === state.selected?.id) : -1;
    if (selected < 0) state.pinned = false;
    if (selected >= 0) state.page = Math.floor(selected/pageSize);
    state.page = Math.max(0,Math.min(state.page,Math.ceil(rows.length/pageSize)-1));
    const start = state.page*pageSize, end = Math.min(rows.length,start+pageSize);
    const page = rows.slice(start,end);
    $("prev").disabled = !start;
    $("next").disabled = end === rows.length;
    $("count").textContent = rows.length ? n(start+1) + "–" + n(end) + t(" из "," of ") + n(rows.length) : t("Нет записей","No entries");
    $("entries").replaceChildren(...page.map(row => {
      const [label,num,,alert] = describe(tab,row);
      const part = button(null,() => this.select(row,true),"record");
      part.dataset.event = row.id;
      const name = el("span",row.owner.short,"who"), number = el("span",num,"number");
      if (tab === "links" && row.to) number.prepend(paint(el("span",null,"dot"),row.to));
      part.title = [row.owner.agent,label,tab === "calls" ? outcome(row) : num].join(" · ");
      if (alert) number.toggleAttribute("data-alert",true);
      name.prepend(paint(el("span",null,"dot"),row.owner));
      part.append(el("time",clock(row.ts)),name,el("span",label,"action"),number);
      return part;
    }));
    if (!rows.length) {
      const empty = trace[tab].length ? t("Нет совпадений. Измените фильтр.","No matches. Try a different filter.") :
        tab === "models" ? t("Отдельные ответы модели не записаны.","No individual model responses recorded.") :
        t("Вызовы пока не записаны.","No calls recorded yet.");
      $("entries").append(el("p",empty,"empty"));
    }
    this.select(selected >= 0 ? rows[selected] : page[0]);
  }

  select(row,clicked = false) {
    if (clicked) this.state.pinned = true;
    this.state.selected = row;
    for (const part of this.$("entries").children) {
      if (part.dataset.event) press(part,part.dataset.event === row?.id);
    }
    this.$("chosen").replaceChildren(...(row ? [detail(this.state.tab,row,this.show)] : []));
    if (clicked && matchMedia("(max-width:780px)").matches) this.$("detail").classList.add("show");
    if (!row) this.hideDetail();
    this.draw();
  }
}
