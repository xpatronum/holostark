import {bind, t} from "./i18n.js";
import {badge, channelPath, date, el, formatter, link, number, roleLabel} from "./board-view.js";
import {totals, tokens} from "./activity.js";

const stamp = formatter(Intl.DateTimeFormat,{
  day:"numeric",month:"short",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"
});
const clock = formatter(Intl.DateTimeFormat,{hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});

function button(label, action, cls) {
  const part = el("button",label,cls);
  part.type = "button";
  part.onclick = action;
  return part;
}

function breakdown(usage) {
  const box = el("div",null,"token-breakdown");
  if (!usage || usage.measured === 0) {
    box.append(el("small",() => t("Агент не передал данные о токенах.","No token usage reported by this agent.")));
    return box;
  }
  for (const [label,total,subset,detail] of [
    [() => t("Вход","Input"),usage.input_tokens,usage.cached_input_tokens,() => t("из кэша","cached")],
    [() => t("Выход","Output"),usage.output_tokens,usage.reasoning_output_tokens,() => t("на рассуждения","for reasoning")],
    [() => t("Всего","Total"),usage.input_tokens + usage.output_tokens]
  ]) {
    const part = el("div");
    part.append(el("small",label),el("b",() => number.format(total)));
    if (subset != null) part.append(el("small",() => t("в т. ч. ","incl. ") + number.format(subset) + " " + detail()));
    box.append(part);
  }
  return box;
}

function eventLine(item) {
  const line = el("li");
  const kind = () => item.kind === "final" ? t("Итог","Final response") :
    item.kind === "progress" ? t("Промежуточный ответ","Progress update") :
    item.seq === 0 ? t("Начало","Start") : t("Шаг","Step");
  line.append(el("time",() => stamp.format(item.ts)),el("small",kind));
  if (item.text) line.append(el("p",item.text));
  else line.append(badge(item));
  return line;
}

// Query all samples only on explicit export. Include older pages in chronological order.
export async function exportLog(load, limit) {
  const chunks = [];
  let next;
  do {
    const page = await load(next);
    chunks.push(page.items.filter(item => item.seq <= limit).reverse().map(item => JSON.stringify(item) + "\n").join(""));
    next = page.next;
  } while (next);
  return new Blob(chunks.reverse(),{type:"application/x-ndjson;charset=utf-8"});
}

function runLabel(item) {
  const line = el("span",null,"run-label");
  line.append(el("b",item.agent),el("span",item.title),badge(item),el("time",() => date.format(item.started_ms)));
  return line;
}

// A page belongs to its dialog. Results of closed or replaced dialogs are discarded.
function pages(host, load, render, empty) {
  const list = el("div",null,"run-list");
  let next;
  const more = button(() => t("Загрузить ещё","Load more"),async () => {
    if (more.disabled) return;
    more.disabled = true;
    bind(more,() => t("Загрузка…","Loading…"));
    try {
      const page = await load(next);
      if (!host.isConnected) return;
      list.append(...page.items.map(render));
      if (!list.childElementCount) {
        if (empty) list.append(el("small",empty));
        else host.hidden = true;
      }
      next = page.next;
      more.hidden = !next;
      bind(more,() => t("Загрузить ещё","Load more"));
    } catch {
      bind(more,() => t("Повторить загрузку","Retry"));
    } finally {
      more.disabled = false;
    }
  },"load-more");
  host.append(list,more);
  more.click();
}

export class ExecutionView {
  constructor(board) {
    this.board = board;
  }

  close() {
    this.controller?.abort();
    this.active = null;
    this.traceRefresh = null;
  }

  panel(title) {
    const fields = this.board.modal(title);
    this.controller = new AbortController();
    const host = el("section",null,"execution-view");
    fields.append(host);
    this.board.$("sheet").scrollTop = 0;
    return host;
  }

  async trace(item) {
    const channel = this.board.channels.find(c => c.run === item.run);
    const fields = this.board.modal(() => t("Вызовы и связи","Calls and links") + (channel ? " · " + channel.project.title : ""));
    const host = el("section",() => t("Загружаю журнал…","Loading log…"),"trace-pane");
    fields.append(host);
    this.board.$("sheet").scrollTop = 0;
    this.controller = new AbortController();
    const {signal} = this.controller;
    try {
      const {openTrace} = await import("./trace.js");
      if (!signal.aborted) this.traceRefresh = openTrace(host,this.board,item,signal);
    } catch {
      if (!signal.aborted) fields.replaceChildren(button(() => t("Загрузить журнал ещё раз","Retry loading log"),() => this.trace(item)));
    }
  }

  async fetch(params,before,events = false) {
    const path = events ? "/activity/events?" : "/activity?";
    const query = new URLSearchParams(params);
    if (before) query.set("before",before);
    const signal = AbortSignal.any([this.controller.signal,AbortSignal.timeout(8000)]);
    return this.board.feed.request(path + query,null,signal);
  }

  costs(rows,title) {
    const host = this.panel(() => t("Токены · ","Tokens · ") + (title || t("Все проекты","All projects")));
    const report = totals(rows), sampled = Date.now();
    host.append(el("p",() => t("С начала учёта по ","All time through ") + clock.format(sampled) +
      t(" · измерено "," · measured ") + report.measured + t(" из "," of ") + report.executions),
      breakdown(report),el("small",() => t(
        "Кэш входит во входные токены. Токены рассуждений входят в выходные. Расход каждого агента учтён отдельно.",
        "Input includes cached tokens. Output includes reasoning tokens. Each agent’s usage is counted separately.")));
    const list = el("div",null,"run-list");
    const channels = new Map(this.board.channels.map(c => [c.run,c]));
    const all = new Set(rows.map(row => row.run)).size > 1;
    const ordered = [...rows].sort((a,b) => b.input_tokens+b.output_tokens - a.input_tokens-a.output_tokens);
    for (const row of ordered) {
      const entry = button(null,() => this.history(row),"run-link");
      const channel = channels.get(row.run);
      const label = el("span");
      label.append(el("b",row.agent));
      if (all && channel) label.append(el("small",() => channelPath(channel)));
      label.append(el("small",() => t("Измерено ","Measured ") + row.measured + t(" из "," of ") + row.executions));
      entry.append(label,el("span",() => tokens(row),"token-number"));
      list.append(entry);
    }
    host.append(list);
  }

  runButton(item) {
    const open = button(null,() => this.show(item),"run-link");
    open.append(runLabel(item),el("span",() => tokens(item.usage),"token-number"));
    return open;
  }

  history({run,agent}) {
    const host = this.panel(() => t("Запуски · ","Runs · ") + agent);
    const channel = this.board.channels.find(c => c.run === run);
    if (channel) host.append(el("small",() => channelPath(channel) + t(" · токены за запуск"," · tokens per run")));
    pages(host,before => this.fetch({run,agent},before),row => this.runButton(row),() => t("Запусков пока нет.","No runs yet."));
  }

  async download(control) {
    const view = this.active;
    const {agent,execution,run,seq} = view.item;
    control.disabled = true;
    bind(control,() => t("Собираю журнал…","Preparing log…"));
    try {
      const file = await exportLog(before => this.fetch({run,execution},before,true),seq);
      if (this.active !== view) return;
      const link = el("a");
      link.href = URL.createObjectURL(file);
      link.download = agent + "-" + execution + ".jsonl";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href),1000);
      bind(control,() => t("Скачать JSONL","Download JSONL"));
    } catch {
      bind(control,() => t("Повторить скачивание","Retry download"));
    } finally {
      control.disabled = false;
    }
  }

  show(item) {
    const {agent,run,parent} = item;
    const host = this.panel(agent);
    const channel = this.board.channels.find(c => c.run === run);
    const actions = el("div",null,"execution-actions");
    if (channel) actions.append(link(() => channelPath(channel),"board",run));
    if (this.board.data.supports_traces) actions.append(button(
      () => t("Вызовы и связи","Calls and links"),() => this.trace(item),"trace-link"));
    actions.append(button(() => t("Все запуски","All runs"),() => this.history(item)));
    const card = this.board.data.cards.find(card => card.run === run && card.agent === agent);
    if (card) actions.append(button(() => t("Карточка агента","Agent profile"),() => this.board.details(card)));
    if (card && this.board.editable) actions.append(button(() => t("Написать","Message"),() => this.board.writeTo(item)));
    actions.append(button(() => t("Скачать JSONL","Download JSONL"),event => this.download(event.currentTarget)));
    host.append(actions,el("strong",item.title));
    const owner = el("div");
    if (parent) host.append(owner);
    const meta = el("div",null,"execution-meta"), meter = el("div");
    const children = el("div",null,"related");
    const log = el("ol",null,"steps");
    const more = button(() => t("Загрузить ещё","Load more"),() => this.timeline(view,true),"load-more");
    const view = this.active = {item, meta, meter, owner, children, log, more, events:new Map()};
    host.append(meta,meter,children,el("h3",() => t("Ход работы","Run details")),log,more);
    this.update(view,item);
    this.relations(view,this.board.roster);
  }

  refresh(agents) {
    this.traceRefresh?.();
    const view = this.active;
    if (!view) return;
    const matches = row => row.run === view.item.run && row.execution === view.item.execution;
    const item = agents.find(matches) || this.board.data.live_recent?.find(row => row.kind === "final" && matches(row));
    if (item && item.seq > view.item.seq) this.update(view,item);
    this.relations(view,agents);
  }

  update(view,item) {
    view.item = item;
    view.meta.replaceChildren(badge(item),el("small",() => {
      const labels = [roleLabel(item.role),item.model,t("Начало ","Started ") + stamp.format(item.started_ms)].filter(Boolean);
      if (item.ts > item.started_ms) {
        const sameDay = new Date(item.ts).toDateString() === new Date(item.started_ms).toDateString();
        labels.push((item.kind === "final" ? t("Конец ","Ended ") : t("Обновлено ","Updated ")) +
          (sameDay ? clock : stamp).format(item.ts));
      }
      return labels.join(" · ");
    }));
    view.meter.replaceChildren(breakdown(item.usage));
    if (!("step" in view) || view.step !== item.step_seq) {
      view.step = item.step_seq;
      this.timeline(view);
    }
  }

  relations(view,agents) {
    const {run,execution,parent} = view.item;
    const linked = agents.filter(row => row.run === run && row.execution);
    if (parent) {
      const owner = linked.find(row => row.execution === parent);
      if (view.parentSeq !== (owner?.seq ?? -1)) {
        view.parentSeq = owner?.seq ?? -1;
        const box = el("div",null,"related");
        box.append(el("small",() => t("Родительский запуск","Parent run")));
        view.owner.replaceChildren(box);
        if (owner) box.append(this.runButton(owner));
        else pages(box,() => this.fetch({run,execution:parent}),row => this.runButton(row),
          () => t("Запуск недоступен.","Run unavailable."));
      }
    }
    const signature = linked.filter(row => row.parent === execution).map(row => row.execution + ":" + row.seq).join("|");
    if (view.childSignature === signature) return;
    view.childSignature = signature;
    const box = el("div",null,"related");
    box.append(el("small",() => t("Дочерние запуски","Child runs")));
    view.children.replaceChildren(box);
    pages(box,before => this.fetch({run,parent:execution},before),row => this.runButton(row));
  }

  async timeline(view,older = false) {
    const {execution,run} = view.item;
    const {log,more,events} = view;
    const request = view.request = Symbol();
    bind(more,() => t("Загрузка…","Loading…"));
    more.hidden = false;
    more.disabled = true;
    try {
      const page = await this.fetch({execution,run,steps:"true"},older ? view.before : null,true);
      if (view !== this.active || view.request !== request) return;
      const overlap = page.items.some(row => events.has(row.seq));
      if (!older && !overlap) events.clear();
      if (older || !overlap) view.before = page.next;
      for (const row of page.items) events.set(row.seq,row);
      const visible = [...events.values()].sort((a,b) => b.seq - a.seq);
      log.replaceChildren(...visible.map(eventLine));
      if (!visible.length) log.append(el("li",() => t("Этапов пока нет.","No steps yet.")));
      bind(more,() => t("Более ранние шаги","Earlier steps"));
      more.onclick = () => this.timeline(view,true);
      more.hidden = !view.before;
    } catch {
      if (view !== this.active || view.request !== request) return;
      bind(more,() => t("Не удалось получить шаги. Повторить","Could not load steps. Retry"));
      more.onclick = () => this.timeline(view,older);
    } finally {
      if (view.request === request) more.disabled = false;
    }
  }
}
