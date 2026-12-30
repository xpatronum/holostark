import {language, t} from "./i18n.js";
import {date, el} from "./board-view.js";
import {AgentInbox} from "./inbox.js";

// Process lifecycle and the last reported work status are independent.
const labels = () => ({
  starting:t("Запускается","Starting"), enabled:t("По расписанию","Scheduled"), running:t("Работает","Running"),
  stopping:t("Завершает проход","Finishing current run"), paused:t("На паузе","Paused"),
  stopped:t("Остановлен","Stopped"), failed:t("Ошибка запуска или работы","Failed"),
  done:t("Завершён","Finished"), unavailable:t("Нет связи","Offline")
});

function monitorHint(state,item) {
  if (state==="paused") return t("После возобновления работа продолжится по расписанию.",
    "Start resumes the selected tasks at the next scheduled check.");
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

  constructor(get,feed) {
    this.get = get;
    this.feed = feed;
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
    this.run = run;
    this.tab = tab;
    this.reports.clear();
    for (const {run,agent,ts,state,note} of cards) {
      if (note && Number.isFinite(ts) && Number.isFinite(new Date(ts).getTime())) {
        this.reports.set(JSON.stringify([run,agent]),{ts,state,note});
      }
    }
    this.render();
  }

  async refresh() {
    if (!this.visible) return;
    this.request?.abort();
    clearTimeout(this.timer);
    const request = this.request = new AbortController();
    const timeout = setTimeout(()=>request.abort("timeout"),6000);
    try {
      const items = await this.feed.request("/controls",null,request.signal);
      if (request.signal.aborted) return;
      const active = this.activeLocals();
      this.items = items;
      this.online = true;
      if (active.some(row=>!this.activeLocals().some(item=>item.id===row.id))) this.feed.onLocalResult?.();
      for (const item of items) if (item.state!=="unavailable") this.errors.delete(item.id);
    } catch {
      if (!request.signal.aborted || request.signal.reason==="timeout") this.online = false;
    } finally {
      clearTimeout(timeout);
      if (this.visible && this.request === request) {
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
    if (!this.visible || !this.online || this.busy.has(item.id) ||
        !this.items.some(row=>row.id===item.id && row.state===item.state)) return;
    this.busy.add(item.id);
    this.errors.delete(item.id);
    this.request?.abort();
    clearTimeout(this.timer);
    this.render();
    try {
      const updated = await this.feed.request("/controls/"+encodeURIComponent(item.id)+path,
        body,AbortSignal.timeout(15000));
      this.items = this.items.map(row=>row.id===updated.id ? updated : row);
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
    if (!node.childElementCount) node.append(el("small",() => t(
      "Только отчёты · управление агентом не подключено",
      "Reports only · agent controls unavailable")));
  }

  render() {
    const list = this.get("agentControls");
    const rows = this.items.filter(item=>(!this.run || item.run===this.run) &&
      (item.type!=="delegate" || ["starting","running","stopping"].includes(item.state)));
    list.hidden = !["board","agents"].includes(this.tab) || !rows.length;
    if (!list.hidden) this.fill(list,rows);
    // Load private questions only in their channel, never in the global overview.
    const selected = new Map();
    if (this.visible && !list.hidden && this.run) {
      for (const item of rows.filter(row=>row.inbox)) {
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
      const selected = this.items.filter(item=>item.run===agent.run && item.agent===agent.agent);
      if (selected.length) this.fill(node,selected);
    }
  }

  fill(list,rows) {
    const reports = rows.map(item=>["local","monitor"].includes(item.type) && this.reports.get(JSON.stringify([item.run,item.agent])));
    const signature = JSON.stringify([language(),this.run,rows,reports,this.online,[...this.busy],[...this.errors]]);
    if (list.dataset.current === signature) return;
    list.dataset.current = signature;
    list.replaceChildren(...rows.map((item,index)=>this.row(item,reports[index])));
  }

  row(item,report) {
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
    if (item.options) {
      const flags = el("div","","monitor-options");
      for (const option of item.options) {
        const toggle = el("button",option.label);
        toggle.type = "button";
        toggle.setAttribute("role","switch");
        toggle.setAttribute("aria-checked",String(option.enabled));
        toggle.disabled = state==="unavailable" || this.busy.has(item.id);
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
    if (item.actions?.includes("send")) {
      const follow = el("button",t("Продолжить","Continue"));
      follow.type = "button";
      follow.disabled = !this.online || this.busy.has(item.id);
      follow.onclick = () => this.followup(item);
      section.append(follow);
    }
    const active = state==="running" || state==="enabled";
    if (!["unavailable","stopping","starting"].includes(state) &&
        (!item.actions || item.actions.includes(active?"stop":"start"))) {
      const label = active ? (monitor?t("Пауза","Pause"):t("Стоп","Stop")) :
        (monitor?t("Возобновить","Start"):item.type==="delegate"?t("Повторить","Retry"):t("Запустить","Start"));
      const button = el("button",this.busy.has(item.id)?t("Подождите…","Please wait…"):label);
      button.type = "button";
      button.disabled = this.busy.has(item.id);
      button.setAttribute("aria-label",label+" · "+item.name);
      button.dataset.action = active?"stop":"start";
      button.onclick = () => this.change(item,{action:button.dataset.action});
      section.append(button);
    }
    if (monitor && report) {
      const details = el("details","","monitor-report");
      const title = report.state==="working" && state==="running" ? t("В работе","In progress") : t("Последний отчёт","Latest report");
      const summary = el("summary",title+" · "+date.format(report.ts));
      details.append(summary,el("small",report.note));
      section.append(details);
    }
    return section;
  }

  localRow(item,state,report) {
    const section = el("section","","agent-control");
    section.dataset.local = "";
    section.dataset.state = state;
    const info = el("div","","local-identity");
    info.append(el("strong",item.name),el("small",item.run+" / "+item.agent));
    const badge = el("span",state==="enabled"?t("Готов","Ready"):labels()[state],"local-state");
    const outcome = el("div","","local-result");
    const error = this.errors.has(item.id) ? t("Изменение не подтверждено. Проверьте статус.",
      "Change unconfirmed. Check the status.") : "";
    const label = report?.state==="working" ? t("В работе","In progress") : t("Последний отчёт","Latest report");
    if (report && report.state!=="queued") {
      outcome.append(el("small",label+" · "+date.format(report.ts)));
    }
    const hint = item.failed && report?.state!=="blocked" ?
      t("Не удалось запустить агента. Проверьте agent.py.","Could not start the agent. Check agent.py.") :
      report?.note && report.state!=="queued" ? report.note :
      t("Нажмите «Запустить» для первой проверки.","Select Run to start the first check.");
    outcome.append(el("p",error || hint));
    if (error || item.failed || report?.state==="blocked") outcome.dataset.error = "";
    section.append(info,badge,outcome);
    const actions = el("div","","local-actions");
    function action(label,key,control) {
      const button = el("button",label);
      button.type = "button";
      button.dataset.action = key;
      button.disabled = control.busy.has(item.id);
      button.setAttribute("aria-label",label+" · "+item.name);
      button.onclick = () => control.change(item,{action:key});
      actions.append(button);
    }
    if (state==="enabled") action(t("Запустить","Run"),"start",this);
    if (["enabled","running","starting"].includes(state)) action(t("Пауза","Pause"),"pause",this);
    if (state==="paused") action(t("Возобновить","Resume"),"resume",this);
    if (state==="stopping") actions.append(el("small",t("Пауза после текущего запуска","Pausing after the current run")));
    if (state==="paused") actions.append(el("small",t("Возобновление разрешит будущие проверки. Для немедленной проверки нажмите «Запустить».","Resume allows future checks. Select Run for an immediate check.")));
    section.append(actions);
    return section;
  }
}
