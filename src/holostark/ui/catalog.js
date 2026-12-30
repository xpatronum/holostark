import {language, t} from "./i18n.js";
import {channelPath, date, el, states} from "./board-view.js";
import {labels} from "./controls.js";
import {renderObservation} from "./monitors.js";

function sourceName(source) {
  return new Map([
    ["local","Python SDK"],["workspace","Workspace"],["rethinkdb","RethinkDB"],
    ["holostar","HoloStar"],["health",t("Диагностика","Health")],
    ["monitor",t("Мониторинг","Monitor")],["process",t("Процесс","Process")],
    ["delegate",t("Поручение","Assignment")],["sdk","SDK"],["activity",t("Вызовы","Calls")]
  ]).get(source) || source;
}

function status(item) {
  if (item.state==="enabled" && item.type==="local") return t("Доступен","Available");
  if (item.state==="observed") return t("На связи","Online");
  return states.get(item.state)?.() || labels()[item.state] || item.state;
}

function button(name,action,style) {
  const node = el("button",name,style);
  node.type = "button";
  node.onclick = action;
  return node;
}

function partial(sources) {
  return t("Не удалось обновить ","Could not refresh ") + sources.map(sourceName).join(", ");
}

export class AgentCatalogView {
  count = 0;
  cards = new Map();

  constructor(board) {
    this.board = board;
    const $ = board.$;
    this.search = $("catalogSearch");
    this.filter = $("catalogFilter");
    this.search.oninput = this.filter.onchange = () => this.update();
  }

  render(controls,rows) {
    this.controls = controls;
    this.rows = rows;
    this.update();
  }

  get paths() {
    return new Map(this.board.channels.map(row=>[row.run,channelPath(row)]));
  }

  update() {
    if (!this.controls) return;
    const {board,controls,rows} = this;
    const $ = board.$;
    const query = this.search.value.trim().toLocaleLowerCase();
    const empty = !!board.localAgents && controls.loaded && controls.online && !rows.length && !controls.run;
    $("firstAgent").hidden = !empty;
    $("team").hidden = empty;
    const channels = this.paths;
    const profiles = new Set(board.data.cards.filter(row=>row.callsign).map(row=>JSON.stringify([row.run,row.agent])));
    const cards = new Map();
    const list = $("catalogItems");
    let managed = 0;
    for (const item of rows) {
      const mode = item.id ? "managed" : "observer";
      if (this.filter.value && this.filter.value!==mode) continue;
      const path = channels.get(item.run);
      const sources = item.sources.map(s=>s==="delegate" && item.provider ? item.provider : sourceName(s));
      if (query && ![item.name,item.agent,item.callsign,item.run,path,...item.sources,...sources]
          .some(s=>s?.toLocaleLowerCase().includes(query))) continue;
      const key = JSON.stringify([item.run,item.agent]);
      if (item.id) managed++;
      const signature = JSON.stringify([language(),path,item,profiles.has(key),controls.online,controls.busy.has(item.id),controls.errors.has(item.id)]);
      const old = this.cards.get(key);
      // Leave focused buttons and expanded observations alone on an unchanged poll.
      const card = old?.signature===signature ? old : this.card(item,path,sources,profiles.has(key),old);
      if (old && old.node!==card.node) list.replaceChild(card.node,old.node);
      cards.set(key,{...card,signature});
    }
    this.count = cards.size;
    if (!board.kanban) {
      $("size").textContent = String(this.count).padStart(2,"0");
      const summary = $("summary");
      summary.replaceChildren();
      if (this.count) {
        summary.append(el("small",t("Управляемые","With controls")+" · "+managed),
          el("small",t("Только наблюдение","Observe only")+" · "+(this.count-managed)));
      }
    }
    const nodes = [...cards.values()].map(({node})=>node);
    if (list.children.length!==nodes.length || nodes.some((node,i)=>list.children[i]!==node)) {
      list.replaceChildren(...nodes);
    }
    this.cards = cards;
    let message = "";
    if (!controls.loaded) message = t("Загружаю агентов…","Loading agents…");
    else if (!controls.online) message = t("Каталог недоступен. Повторное подключение…","Catalog unavailable. Reconnecting…");
    else if (controls.unavailable?.length) message = partial(controls.unavailable);
    else if (!cards.size) message = rows.length ? t("Нет совпадений","No matches") : t("Пока нет агентов","No agents yet");
    $("catalogNotice").hidden = !message;
    $("catalogNotice").textContent = message;
  }

  card(item,path,sources,profile,old) {
    const {controls,board} = this;
    const {run,agent,report} = item;
    const node = el("section",null,"agent-control catalog-card");
    node.dataset.state = controls.online ? item.state : "unavailable";
    const name = item.id ? item.name : item.callsign || item.name;
    const identity = el("div",null,"catalog-identity");
    const state = controls.online ? status(item) : labels().unavailable;
    const title = el("strong");
    if (profile) {
      const open = button(name,()=>{
        const card = board.data.cards.find(row=>row.run===run && row.agent===agent);
        if (card) board.details(card);
      },"catalog-profile");
      open.title = t("Карточка агента","Agent profile");
      title.append(open);
    } else title.textContent = name;
    identity.append(title,el("span",state,"local-state"));
    const meta = el("div",null,"catalog-meta");
    meta.append(el("small",(path || run)+" / "+agent));
    meta.title = run+" / "+agent;
    const tags = el("div",null,"catalog-sources");
    for (const source of sources) tags.append(el("span",source));
    if (!item.id) tags.append(el("span",t("Только наблюдение","Observe only"),"observer"));
    node.append(identity,meta,tags);
    const result = el("div",null,"catalog-result");
    if (report) {
      const label = item.id ? status(report) : t("Обновлено","Updated");
      result.append(el("small",label+" · "+date.format(report.ts)));
      result.append(el("p",report.note || report.title));
    } else result.append(el("p",item.type==="local" ? t("Первый запуск ещё впереди","No runs yet") :
      t("Нет отчёта","No report yet"),"muted"));
    if (controls.errors.has(item.id) || item.failed) {
      result.append(el("small",t("Проверьте состояние агента","Check the agent status"),"catalog-error"));
    }
    node.append(result);
    let health;
    if (item.health) {
      health = el("details",null,"catalog-health");
      health.append(el("summary"),el("div",null,"watch-info"));
      health.open = old?.health?.open || false;
      const sample = !controls.online && item.health.observation ? {...item.health,error:"stale"} : item.health;
      renderObservation(sample,health);
      node.append(health);
    }
    controls.settings(node,item);
    const actions = el("div",null,"local-actions");
    controls.commands(actions,item);
    if (item.type==="local" && item.state==="paused") {
      node.append(el("small",t("Возобновление разрешит будущие проверки без немедленного запуска.",
        "Resume enables future checks without starting a run.")));
    }
    if (item.state==="stopping") node.append(el("small",t("Завершается текущий проход","Finishing current run")));
    if (item.executions?.length) {
      actions.append(button(t("Вызовы","Calls"),()=>board.executions.trace(item.executions[0]),"catalog-link"));
    }
    actions.append(button(t("История","History"),()=>this.history(item),"catalog-link"));
    node.append(actions);
    return {node,health};
  }

  close() {
    this.request?.abort();
  }

  async history({run,agent,name}) {
    const fields = this.board.modal(() => t("Запуски · ","Runs · ")+name);
    const host = el("div",null,"catalog-history");
    host.append(el("small",() => t("Загружаю историю…","Loading history…")));
    const location = el("small",() => (this.paths.get(run) || run)+" / "+agent);
    location.title = run+" / "+agent;
    fields.append(location,host);
    this.request = new AbortController();
    const {signal} = this.request;
    try {
      const query = new URLSearchParams({run,agent});
      const data = await this.board.feed.request("/catalog/history?"+query,null,
        AbortSignal.any([signal,AbortSignal.timeout(12000)]));
      if (signal.aborted) return;
      host.replaceChildren();
      if (data.unavailable.length) host.append(el("p",()=>partial(data.unavailable)));
      if (!data.items.length && !data.unavailable.length) {
        host.append(el("p",()=>t("Нет записанных запусков","No recorded runs")));
      }
      for (const entry of data.items) {
        const row = el("div");
        row.append(el("small",()=>date.format(entry.started_ms)+" · "+sourceName(entry.mode)+" · "+status(entry)));
        if (entry.note) row.append(el("p",entry.note));
        if (entry.trace) row.append(button(()=>t("Вызовы и связи","Calls and links"),()=>
          this.board.executions.trace({run,agent,execution:entry.execution}),"trace-link"));
        host.append(row);
      }
    } catch {
      if (!signal.aborted) host.replaceChildren(button(()=>t("Загрузить ещё раз","Retry"),()=>this.history({run,agent,name})));
    }
  }
}
