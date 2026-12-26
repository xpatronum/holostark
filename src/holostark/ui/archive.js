import {reportChart} from "./analytics.js";

// Load history on demand, independently of the live board snapshot.
const date = new Intl.DateTimeFormat("ru-RU",{day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"});
const metrics = {found:"Найдено",checked:"Проверено",sent:"Отправлено",pending:"Ждут решения",
  uncertain:"Без подтверждения",replies:"Ответов",completed:"Завершено"};

const discoveryLabels = {
  pages:"Страниц", discovered:"В выдаче", duplicates:"Повторов", excluded:"Исключено",
  recent:"Уже проверено", from_queue:"Из очереди", reviewed:"Оценено", eligible:"Подходят",
  remaining:"Ещё не проверено", queued:"В очереди"
};

export function discoverySummary(counts) {
  return Object.entries(discoveryLabels)
    .filter(([key])=>Number.isSafeInteger(counts[key]) && counts[key]>=0)
    .map(([key,label])=>label+" "+counts[key]).join(" · ");
}

function node(tag,value="") {
  const part = document.createElement(tag);
  part.textContent = value;
  return part;
}

function table(chart) {
  const scroll = node("div");
  scroll.className = "report-table";
  const grid = node("table");
  const head = grid.insertRow();
  head.append(node("th",chart.unit),...chart.series.map(s=>node("th",s.name)));
  chart.labels.forEach((label,i)=>{
    const row = grid.insertRow();
    row.append(node("th",label),...chart.series.map(s=>node("td",s.values[i] ?? "—")));
  });
  scroll.append(grid);
  return scroll;
}

function report(item) {
  const part = node("article");
  part.append(node("small",item.author + " · " + date.format(item.ts)), node("h3",item.title));
  if (item.text) part.append(node("p",item.text));
  if (item.math) part.append(node("code",item.math));
  if (item.chart) {
    const plot = node("div"), data = node("details");
    data.append(node("summary","Данные графика"),table(item.chart));
    part.append(plot,data);
    reportChart(plot,item.chart).catch(()=>{ plot.hidden = true; data.open = true; });
  }
  return part;
}

function execution(item,agents,badge) {
  const part = node("article");
  const top = node("div");
  const agent = agents.find(a=>a.run===item.run && a.agent===item.agent);
  top.append(node("b",agent?.callsign || item.agent),badge(item),node("time",date.format(item.started_ms)));
  part.append(top);
  const info = [item.mode,Math.max(0,Math.round((item.updated_ms-item.started_ms)/1000))+" с"];
  if (item.tool_calls!=null) info.push("Вызовов инструментов "+item.tool_calls);
  part.append(node("small",info.join(" · ")));
  if (item.discovery) part.append(node("p",discoverySummary(item.discovery)));
  if (item.outcomes) {
    const rows = Object.entries(item.outcomes).map(([key,value])=>
      (metrics[key] || key)+" "+(Array.isArray(value) ? value.length : value));
    part.append(node("p",rows.join(" · ")));
  }
  if (item.reasons.length) part.append(node("small",item.reasons.join(", ")));
  return part;
}

export function showArchive(host, feed, agents, badge, run, agent) {
  const query = new URLSearchParams();
  if (run) query.set("run",run);
  if (agent) query.set("agent",agent);
  const list = node("section"), more = node("button","Загрузить ещё");
  list.className = "agent-archive";
  more.type = "button";
  host.append(list,more);
  more.onclick = async () => {
    if (more.disabled) return;
    more.disabled = true;
    more.textContent = "Загрузка…";
    try {
      const path = agent ? "/reports?" : "/executions?";
      const page = await feed.request(path+query,null,AbortSignal.timeout(7000));
      if (!list.isConnected) return;
      list.append(...page.items.map(item=>agent ? report(item) : execution(item,agents,badge)));
      if (!list.childElementCount) list.append(node("small",agent ? "Отчётов пока нет" : "Запусков пока нет"));
      more.hidden = !page.next;
      if (page.next) query.set("before",page.next);
      more.textContent = "Загрузить ещё";
    } catch {
      more.textContent = "Не удалось загрузить. Повторить";
    } finally {
      more.disabled = false;
    }
  };
  more.click();
}
