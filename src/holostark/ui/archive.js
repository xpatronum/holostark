import {bind, t} from "./i18n.js";
import {date, el} from "./board-view.js";
import {reportChart} from "./analytics.js";

// Load history on demand, independently of the live board snapshot.
const metrics = () => ({
  found:t("Найдено","Found"),checked:t("Проверено","Checked"),sent:t("Отправлено","Sent"),
  pending:t("Ждут решения","Pending"),
  uncertain:t("Без подтверждения","Unconfirmed"),replies:t("Ответов","Replies"),completed:t("Завершено","Completed")});

const discoveryLabels = () => ({
  pages:t("Страниц","Pages"), discovered:t("В выдаче","Results"),
  duplicates:t("Повторов","Duplicates"), excluded:t("Исключено","Excluded"),
  recent:t("Уже проверено","Already checked"), from_queue:t("Из очереди","From queue"),
  reviewed:t("Оценено","Reviewed"), eligible:t("Подходят","Eligible"),
  remaining:t("Ещё не проверено","Unreviewed"), queued:t("В очереди","Queued")
});

export function discoverySummary(counts) {
  return Object.entries(discoveryLabels())
    .filter(([key])=>Number.isSafeInteger(counts[key]) && counts[key]>=0)
    .map(([key,label])=>label+" "+counts[key]).join(" · ");
}

function table(chart) {
  const scroll = el("div");
  scroll.className = "report-table";
  const grid = el("table");
  const head = grid.insertRow();
  head.append(el("th",chart.unit),...chart.series.map(s=>el("th",s.name)));
  chart.labels.forEach((label,i)=>{
    const row = grid.insertRow();
    row.append(el("th",label),...chart.series.map(s=>el("td",s.values[i] ?? "—")));
  });
  scroll.append(grid);
  return scroll;
}

function report(item) {
  const part = el("article");
  part.append(el("small",() => (item.author === "Вы" ? t("Вы","You") : item.author) + " · " + date.format(item.ts)), el("h3",item.title));
  if (item.text) part.append(el("p",item.text));
  if (item.math) part.append(el("code",item.math));
  if (item.chart) {
    const plot = el("div"), data = el("details");
    data.append(el("summary",() => t("Данные графика","Chart data")),table(item.chart));
    part.append(plot,data);
    reportChart(plot,item.chart).catch(()=>{ plot.hidden = true; data.open = true; });
  }
  return part;
}

function execution(item,agents,badge) {
  const part = el("article");
  const top = el("div");
  const agent = agents.find(a=>a.run===item.run && a.agent===item.agent);
  top.append(el("b",agent?.callsign || item.agent),badge(item),el("time",() => date.format(item.started_ms)));
  part.append(top);
  part.append(el("small",() => {
    const info = [item.mode,Math.max(0,Math.round((item.updated_ms-item.started_ms)/1000))+t(" с"," s")];
    if (item.tool_calls!=null) info.push(t("Вызовов инструментов ","Tool calls ")+item.tool_calls);
    return info.join(" · ");
  }));
  if (item.discovery) part.append(el("p",() => discoverySummary(item.discovery)));
  if (item.outcomes) {
    part.append(el("p",() => {
      const labels = metrics();
      return Object.entries(item.outcomes).map(([key,value]) =>
        (labels[key] || key)+" "+(Array.isArray(value) ? value.length : value)).join(" · ");
    }));
  }
  if (item.reasons.length) part.append(el("small",item.reasons.join(", ")));
  return part;
}

export function showArchive(host, feed, agents, badge, run, agent) {
  const query = new URLSearchParams();
  if (run) query.set("run",run);
  if (agent) query.set("agent",agent);
  const list = el("section"), more = el("button",() => t("Загрузить ещё","Load more"));
  list.className = "agent-archive";
  more.type = "button";
  host.append(list,more);
  more.onclick = async () => {
    if (more.disabled) return;
    more.disabled = true;
    bind(more,() => t("Загрузка…","Loading…"));
    try {
      const path = agent ? "/reports?" : "/executions?";
      const page = await feed.request(path+query,null,AbortSignal.timeout(7000));
      if (!list.isConnected) return;
      list.append(...page.items.map(item=>agent ? report(item) : execution(item,agents,badge)));
      if (!list.childElementCount) list.append(el("small",() => agent ? t("Отчётов пока нет","No reports yet") :
        t("Запусков пока нет","No runs yet")));
      more.hidden = !page.next;
      if (page.next) query.set("before",page.next);
      bind(more,() => t("Загрузить ещё","Load more"));
    } catch {
      bind(more,() => t("Не удалось загрузить. Повторить","Could not load. Retry"));
    } finally {
      more.disabled = false;
    }
  };
  more.click();
}
