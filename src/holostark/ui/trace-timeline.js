import {t} from "./i18n.js";
import {el,formatter,number,states} from "./board-view.js";
import {tokens} from "./activity.js";

const decimal = formatter(Intl.NumberFormat,{maximumFractionDigits:2});
const date = formatter(Intl.DateTimeFormat,{day:"numeric",month:"short",year:"numeric"});
const time = formatter(Intl.DateTimeFormat,{hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});
const colors = ["#6fdbb2","#87b5ff","#cea2fb","#efb06f","#f58ea3","#8ad9e2","#d7dd83"];

export const clock = ts => time.format(ts);
export const n = value => value == null ? "—" : number.format(value);
export const press = (node,on) => node.setAttribute("aria-pressed",String(on));
export function button(text,action,cls) {
  const part = el("button",text,cls);
  part.type = "button";
  part.onclick = action;
  return part;
}

export function paint(element,agent) {
  element.style.setProperty("--color",colors[agent.index % colors.length]);
  element.style.setProperty("--pale","color-mix(in srgb,var(--color) 14%,var(--sheet))");
  return element;
}

export function duration(ms) {
  if (ms == null) return "—";
  if (ms < 1000) return n(ms) + t(" мс"," ms");
  if (ms < 60e3) return decimal.format(ms/1000) + t(" с"," s");
  const s = Math.round(ms/1000);
  return s >= 3600 ? Math.floor(s/3600) + t(" ч "," h ") + Math.floor(s/60)%60 + t(" мин"," min") :
    Math.floor(s/60) + t(" мин "," min ") + s%60 + t(" с"," s");
}

export function overview($,trace) {
  const {root,agents,items,start,end,peak,calls,sums,links} = trace;
  const state = trace.active && !root.active ? "working" : root.state;
  $("title").textContent = root.title;
  $("state").dataset.state = state;
  $("state").textContent = states.get(state)?.() || state;
  $("dates").textContent = date.format(start) + " · " + clock(start) + " – " +
    (date.format(start) === date.format(end) ? "" : date.format(end) + " · ") + clock(end) +
    t(" по местному времени · "," local time · ") + duration(end-start);
  $("content").hidden = false;
  $("download").disabled = !items.length;
  $("missing").hidden = Boolean(items.length);
  const started = calls.filter(c => c.start);
  const orphaned = calls.length - started.length;
  const missing = started.filter(row => !row.end).length;
  const messages = links.filter(row => row.relation === "message").length;
  const cache = sums.input_tokens && sums.cached_input_tokens != null ?
    decimal.format(100*sums.cached_input_tokens/sums.input_tokens) +
      t(" % входа из кэша","% of input cached") : t("вход и выход","input and output");
  const metrics = [
    [t("Запуски агентов","Agent runs"),n(agents.length),
      peak.count > 1 ? t("одновременно до ","peak concurrency · ") + peak.count : t("по одному","one at a time")],
    [t("Вызовы","Calls"),n(items.length ? started.length : null),!items.length ? t("нет данных","no data") :
      orphaned ? t("без начала · ","missing start · ") + orphaned :
      missing ? t("без ответа · ","no result · ") + missing : t("с ответом · ","with result · ") + n(started.length)],
    [t("Сообщения агентов","Agent messages"),n(items.length ? messages : null),!items.length ? t("нет данных","no data") :
      t("между исполнителями · ","between peers · ") + n(links.filter(row => row.lateral).length)],
    [t("Токены","Tokens"),tokens(sums),sums.measured === agents.length ? cache :
      t("измерено · ","measured · ") + sums.measured + t(" из "," of ") + agents.length]
  ];
  $("metrics").replaceChildren(...metrics.map(([name,value,note]) => {
    const box = el("div",null,"metric");
    box.append(el("span",name),el("b",value),el("small",note));
    return box;
  }));
  $("scale").hidden = peak.count < 2;
  $("direct").hidden = !links.some(row => row.lateral);
}

function offset(ms) {
  if (ms < 1000 && ms > 0) return n(Math.round(ms)) + t(" мс"," ms");
  const s = Math.round(ms/1000);
  return Math.floor(s/60) + ":" + String(s%60).padStart(2,"0");
}

export function timeline($,trace,state,filter) {
  const {peak,agents} = trace;
  const zoom = state.zoom && peak.count > 1;
  press($("whole"),!zoom);
  press($("zoom"),zoom);
  const padding = Math.min(60000,(peak.end-peak.ts)/4);
  const start = zoom ? Math.max(trace.start,peak.ts-padding) : trace.start;
  const end = zoom ? Math.min(trace.end,peak.end+padding) : trace.end;
  const range = Math.max(end-start,1);
  const pct = ts => 100*(ts-start)/range + "%";
  const head = el("div",null,"axis"), scale = el("span",null,"axispos");
  const width = $("lanes").clientWidth;
  const ticks = width < 400 ? 2 : width < 600 ? 3 : width < 900 ? 5 : 8;
  const marks = Array.from({length:ticks+1},(_,i) => start + range*i/ticks);
  for (const ts of marks) {
    const tick = el("span",offset(ts-trace.start),"tick");
    tick.style.left = pct(ts);
    scale.append(tick);
  }
  head.append(el("span",t("Исполнитель","Agent")),scale,
    el("span",width < 550 ? t("Выз.","Calls") : t("Вызовы","Calls")),el("span",t("Токены","Tokens")));
  const lines = agents.map(a => {
    const line = paint(button(null,() => filter(a.execution),"lane"),a);
    line.title = [a.agent,a.title,states.get(a.state)?.(),duration(a.end-a.started_ms),
      tokens(a.usage) + t(" токенов"," tokens")].join(" · ");
    press(line,state.agent === a.execution);
    const identity = el("span",null,"identity" + (a.depth ? " sub" : ""));
    const name = el("span",null,"name");
    name.append(el("b",a.short),el("small",a.active || a.state === "blocked" ? states.get(a.state)?.() + " · " + a.title : a.title));
    if (a.depth > 1) identity.style.paddingLeft = Math.min(a.depth,4)*10 + "px";
    identity.append(el("span",a.short[0].toUpperCase(),"icon"),name);
    const track = el("span",null,"track");
    function mark(ts,cls) {
      const pin = el("i",null,cls);
      pin.style.left = pct(ts);
      track.append(pin);
      return pin;
    }
    for (const ts of marks) mark(ts,"guide");
    const from = Math.max(start,a.started_ms), to = Math.min(end,a.end);
    if (from <= to) {
      mark(from,"range").style.width = 100*(to-from)/range + "%";
      // Collapse coincident marks within the same pixel without losing rows in the log.
      const pixels = new Set();
      for (const {ts} of a.calls) {
        const pixel = Math.round((ts-start)*width/range);
        if (ts >= start && ts <= end && !pixels.has(pixel)) {
          mark(ts,"mark");
          pixels.add(pixel);
        }
      }
    }
    const selected = state.selected;
    if (selected?.owner === a && selected.ts >= start && selected.ts <= end) mark(selected.ts,"cross");
    line.append(identity,track,el("span",n(trace.items.length ? a.calls.length : null)),el("span",tokens(a.usage)));
    return line;
  });
  $("lanes").replaceChildren(head,...lines);
  $("tip").textContent = zoom ?
    t("Одновременно открыто ","Concurrent runs · ") + peak.count + " · " + clock(peak.ts) + " – " + clock(peak.end) +
      t(". Журнал охватывает весь запуск.",". The log covers the full run.") :
    t("Штрихи отмечают вызовы. Нажмите на агента, чтобы отфильтровать журнал.",
      "Ticks indicate tool calls. Select an agent to filter the log.");
}

export function usageTable(trace,filter) {
  const table = el("table"), body = el("tbody"), head = el("thead"), foot = el("tfoot");
  const labels = el("tr");
  const columns = t(["Агент","Ответы","Вход","Из кэша","Выход","Из них рассуждения","Всего"],
    ["Agent","Responses","Input","Cached","Output","Reasoning","Total"]);
  for (const label of columns) labels.append(el("th",label));
  head.append(labels);
  function row(name,count,usage) {
    const line = el("tr"), cell = el("td");
    cell.append(name);
    line.append(cell,el("td",n(count)));
    for (const key of ["input_tokens","cached_input_tokens","output_tokens","reasoning_output_tokens"]) {
      line.append(el("td",n(usage?.[key])));
    }
    line.append(el("td",tokens(usage)));
    return line;
  }
  for (const agent of trace.agents) {
    const name = button(agent.agent,() => filter(agent.execution));
    name.prepend(paint(el("span",null,"dot"),agent));
    body.append(row(name,agent.replies.length,agent.usage));
  }
  foot.append(row(t("Итого","Total"),trace.models.length,trace.sums.measured ? trace.sums : null));
  table.append(head,body,foot);
  return table;
}
