import {language, t} from "./i18n.js";
import {date, el} from "./board-view.js";
import {AgentInbox} from "./inbox.js";

// Process lifecycle and the last reported work status are independent.
export const labels = () => ({
  starting:t("Запускается","Starting"), enabled:t("По расписанию","Scheduled"), running:t("Работает","Running"),
  listening:t("Ждёт события","Listening"),
  stopping:t("Завершает проход","Finishing current run"), paused:t("На паузе","Paused"),
  stopped:t("Остановлен","Stopped"), failed:t("Ошибка запуска или работы","Failed"),
  done:t("Завершён","Finished"), unavailable:t("Нет связи","Offline")
});

function monitorHint(state,item) {
  if (state==="paused") return t("После возобновления работа продолжится по расписанию.",
    "Resume schedules the selected tasks for the next check.");
  if (state==="running") return t("Пауза вступит в силу после текущей проверки.",
    "Select Pause to stop after the current check.");
  if (item.options && !item.options.some(o=>o.enabled)) return t("Все задачи выключены. Выберите нужные задачи.",
    "All tasks are off. Select the tasks to run.");
  return t("Ожидание запуска по расписанию. Пауза отключит следующие запуски.",
    "Waiting for the next scheduled run. Select Pause to suspend the schedule.");
}

export class AgentControls {
  items = [];
  inboxes = new Map();
  busy = new Set();
  errors = new Set();
  reports = new Map();
  online = false;

  constructor(get,feed,{manual=true,catalog}={}) {
    this.get = get;
    this.feed = feed;
    this.manual = manual;
    this.catalog = catalog;
  }

  get path() {
    if (this.catalog && this.tab==="agents") {
      return "/catalog" + (this.run ? "?run="+encodeURIComponent(this.run) : "");
    }
    return this.manual ? "/controls" : null;
  }

  show(visible) {
    this.visible = visible;
    this.request?.abort();
    clearTimeout(this.timer);
    if (!visible) {
      for (const box of this.inboxes.values()) box.show(false);
      return;
    }
    this.online = false;
    this.render();
    this.refresh();
  }

  select(run,tab,cards=[]) {
    const before = this.path;
    this.run = run;
    this.tab = tab;
    this.reports.clear();
    for (const {run,agent,ts,state,note,title,sdk_execution} of cards) {
      if ((note || title) && Number.isFinite(ts) && Number.isFinite(new Date(ts).getTime())) {
        this.reports.set(JSON.stringify([run,agent]),{ts,state,note,title,sdk_execution});
      }
    }
    // route() can select a destination before the board becomes visible again.
    if (this.path !== before) {
      this.items = [];
      this.unavailable = [];
      this.loaded = this.online = false;
      this.refresh();
    }
    this.render();
  }

  async refresh() {
    if (!this.visible) return;
    this.request?.abort();
    clearTimeout(this.timer);
    if (!this.path) return;
    const request = this.request = new AbortController();
    const timeout = setTimeout(()=>request.abort("timeout"),12000);
    try {
      const data = await this.feed.request(this.path,null,request.signal);
      request.signal.throwIfAborted();
      const active = this.activeLocals();
      this.items = Array.isArray(data) ? data : data.items;
      this.unavailable = data.unavailable || [];
      this.online = true;
      if (active.some(row=>!this.activeLocals().some(item=>item.id===row.id))) this.feed.onLocalResult?.();
      for (const item of this.items) if (item.state!=="unavailable") this.errors.delete(item.id);
    } catch {
      if (!request.signal.aborted || request.signal.reason==="timeout") this.online = false;
    } finally {
      clearTimeout(timeout);
      if (this.visible && this.path && this.request === request && (!request.signal.aborted || request.signal.reason==="timeout")) {
        this.loaded = true;
        this.render();
        const delay = this.online && this.activeLocals().length ? 800 : 4000;
        this.timer = setTimeout(()=>this.refresh(),delay);
      }
    }
  }

  activeLocals() {
    return this.items.filter(item=>item.type==="local" && ["starting","running","stopping"].includes(item.state));
  }

  async change(item, body, path = "") {
    const current = this.items.find(row=>row.id===item.id && row.state===item.state);
    if (!this.visible || !this.manual || !this.online || !item.id || this.busy.has(item.id) ||
        !current || (!path && !current.actions?.includes(body.action))) return;
    this.busy.add(item.id);
    this.errors.delete(item.id);
    this.request?.abort();
    clearTimeout(this.timer);
    this.render();
    try {
      const updated = await this.feed.request("/controls/"+encodeURIComponent(item.id)+path,
        body,AbortSignal.timeout(15000));
      this.items = this.items.map(row=>row.id===updated.id ? {...row,...updated} : row);
    } catch {
      this.errors.add(item.id);
    } finally {
      this.busy.delete(item.id);
      this.render();
      this.refresh();
    }
  }

  details(node,agent) {
    this.detail = {node,agent};
    this.render();
  }

  render() {
    const list = this.get("agentControls");
    const browsing = this.catalog && this.tab==="agents";
    const rows = this.items.filter(item=>(!this.run || item.run===this.run) && (browsing ||
      (item.id && (item.type!=="delegate" || ["starting","running","stopping"].includes(item.state)))));
    if (browsing) this.catalog.render(this,rows);
    list.hidden = !!browsing || !["board","agents"].includes(this.tab) || !rows.length;
    if (!list.hidden) this.fill(list,rows);
    // Load private questions only in their channel, never in the global overview.
    const selected = new Map();
    if (this.visible && this.manual && (!list.hidden || browsing) && this.run) {
      for (const item of rows.filter(row=>row.id && row.inbox)) {
        if (!this.inboxes.has(item.id)) {
          const box = new AgentInbox(this.feed,item);
          this.inboxes.set(item.id,box);
          this.get("agentInboxes").append(box.node);
        }
        if (this.openInbox === item.id) {
          this.inboxes.get(item.id).node.open = true;
          this.openInbox = null;
        }
        selected.set(item.id,this.online && !this.busy.has(item.id) ? item.state : "unavailable");
      }
    }
    for (const [id,box] of this.inboxes) box.show(selected.has(id),selected.get(id));
    if (this.detail?.node.isConnected) {
      const {node,agent} = this.detail;
      const selected = this.items.filter(item=>item.id && item.run===agent.run && item.agent===agent.agent);
      this.fill(node,selected);
    }
  }

  report(item) {
    const card = this.reports.get(JSON.stringify([item.run,item.agent]));
    if (item.type==="monitor") return card?.note ? card : null;
    if (item.type!=="local") return null;
    const local = item.report;
    if (!local || !card) return local || card;
    // The hub may receive progress for this SDK pass after the local worker has stopped.
    if (local.sdk_execution && card.sdk_execution===local.sdk_execution && card.state==="working") return local;
    return card.ts>local.ts ? card : local;
  }

  fill(list,rows) {
    const paths = this.catalog?.paths;
    const display = rows.map(item=>({...item,report:this.report(item),path:paths?.get(item.run)}));
    const signature = JSON.stringify([language(),this.run,display,this.online,[...this.busy],[...this.errors]]);
    if (list.dataset.current === signature) return;
    list.dataset.current = signature;
    list.replaceChildren(...display.map(item=>this.row(item)));
    if (!rows.length) list.append(el("small",() => t(
      "Только отчёты · управление агентом не подключено",
      "Reports only · agent controls unavailable")));
  }

  row(item) {
    const {report} = item;
    const state = this.online ? item.state : "unavailable";
    if (item.type === "local") return this.localRow(item,state,report);
    const monitor = item.type==="monitor";
    const section = el("section","","agent-control");
    section.dataset.state = state;
    if (monitor) section.dataset.monitor = "";
    const info = el("div","");
    info.append(el("strong",item.name+" · "+labels()[state]));
    const hint = item.type==="delegate" ?
      (item.synced ? item.provider+" · "+item.run : t("Статус на доске не подтверждён","Board status unconfirmed")) :
      state==="stopping" ? t("Новые запуски отключены. Текущий проход завершается.",
        "New runs are disabled. The current run is finishing.") :
      state==="unavailable" ? t("Управление недоступно","Controls unavailable") :
      monitor ? monitorHint(state,item) :
      t("Процесс HoloStark","HoloStark process");
    info.append(el("small",this.errors.has(item.id) ?
      t("Изменение не подтверждено. Проверьте статус.","Change unconfirmed. Check the status.") : hint));
    section.append(info);
    this.settings(section,item);
    this.commands(section,item);
    if (monitor && report) {
      const details = el("details","","monitor-report");
      const title = report.state==="working" && state==="running" ? t("В работе","In progress") : t("Последний отчёт","Latest report");
      const summary = el("summary",title+" · "+date.format(report.ts));
      details.append(summary,el("small",report.note));
      section.append(details);
    }
    return section;
  }

  settings(section,item) {
    if (!this.manual || !item.id) return;
    if (item.options) {
      const flags = el("div","","monitor-options");
      for (const option of item.options) {
        const toggle = el("button",option.label);
        toggle.type = "button";
        toggle.setAttribute("role","switch");
        toggle.setAttribute("aria-checked",String(option.enabled));
        toggle.disabled = !this.online || item.state==="unavailable" || this.busy.has(item.id);
        toggle.onclick = () => this.change(item,{key:option.key,enabled:!option.enabled},"/settings");
        flags.append(toggle);
      }
      section.append(flags);
    }
    if (item.inbox && !this.run) {
      const link = el("a",t("Вопросы и ответы","Questions and answers"));
      link.href = "#board?run="+encodeURIComponent(item.run);
      link.onclick = () => { this.openInbox = item.id; };
      section.append(link);
    }
  }

  commands(section,item) {
    if (!this.manual || !item.id || !this.online || item.state==="unavailable") return;
    const names = new Map([
      ["start",item.type==="delegate" ? t("Повторить","Retry") :
        item.type==="local" ? t("Запустить","Run") : t("Запустить","Start")],
      ["stop",t("Стоп","Stop")],["pause",t("Пауза","Pause")],
      ["resume",t("Возобновить","Resume")],["send",t("Продолжить","Continue")]
    ]);
    for (const action of item.actions || []) {
      const label = names.get(action);
      if (!label || (action==="send" && !this.followup)) continue;
      const button = el("button",label);
      button.type = "button";
      button.disabled = this.busy.has(item.id);
      button.setAttribute("aria-label",label+" · "+item.name);
      button.dataset.action = action;
      button.onclick = action==="send" ? () => this.followup(item) : () => this.change(item,{action});
      section.append(button);
    }
  }

  localRow(item,state,report) {
    const section = el("section","","agent-control");
    section.dataset.local = "";
    section.dataset.state = state;
    const info = el("div","","local-identity");
    const location = el("small",(item.path || item.run)+" / "+item.agent);
    location.title = item.run+" / "+item.agent;
    info.append(el("strong",item.name),location);
    const badge = el("span",state==="enabled"?t("Готов","Ready"):labels()[state],"local-state");
    const outcome = el("div","","local-result");
    const hasReport = report && report.state!=="queued";
    if (hasReport) {
      const label = report.state==="working" ? t("В работе","In progress") : t("Последний отчёт","Latest report");
      outcome.append(el("small",label+" · "+date.format(report.ts)),el("p",report.note || report.title));
    }
    if (this.errors.has(item.id)) {
      outcome.append(el("p",t("Изменение не подтверждено. Проверьте статус.","Change unconfirmed. Check the status.")));
    } else if (item.requires_socket && state==="unavailable") {
      outcome.append(el("p",t("Для подписки подключите рабочее пространство через сокет.",
        "Connect the workspace socket to receive events.")));
    } else if (item.failed && item.event_driven) {
      outcome.append(el("p",t("Проверьте YAML агента и версию рабочего пространства.",
        "Check the agent YAML and workspace version.")));
    } else if (item.failed && report?.state!=="blocked" && report?.state!=="stopped") {
      outcome.append(el("p",hasReport ? t("Проверьте состояние агента","Check the agent status") :
        t("Не удалось запустить агента. Проверьте agent.py.","Could not start the agent. Check agent.py.")));
    } else if (!hasReport && item.event_driven && state==="enabled") {
      outcome.append(el("p",t("Нажмите «Запустить», чтобы ждать события.","Select Run to listen for events.")));
    } else if (!hasReport && state==="listening") {
      outcome.append(el("p",t("Отчёт появится после первого события.","The first event will produce a report.")));
    } else if (!hasReport) {
      outcome.append(el("p",state==="enabled" ? t("Нажмите «Запустить» для проверки.","Select Run to start a check.") :
        t("Нет отчёта","No report yet")));
    }
    if (this.errors.has(item.id) || item.failed || report?.state==="blocked") outcome.dataset.error = "";
    section.append(info,badge,outcome);
    const actions = el("div","","local-actions");
    this.commands(actions,item);
    if (state==="stopping") actions.append(el("small",t("Пауза после текущего запуска","Pausing after the current run")));
    if (state==="paused" && !item.event_driven) actions.append(el("small",t("Возобновление разрешит будущие проверки. Для немедленной проверки нажмите «Запустить».","Resume allows future checks. Select Run for an immediate check.")));
    section.append(actions);
    return section;
  }
}
