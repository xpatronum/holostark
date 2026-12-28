import {AgentInbox} from "./inbox.js";

// Process lifecycle and the last reported work status are independent.
const labels = {
  starting:"Запускается", enabled:"Расписание включено", running:"Работает", stopping:"Завершает проход", paused:"На паузе",
  stopped:"Остановлен", failed:"Ошибка запуска или работы", done:"Завершён", unavailable:"Нет связи"
};
const reportTime = new Intl.DateTimeFormat("ru-RU",{day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"});

function monitorHint(state,item) {
  if (state==="paused") return "«Старт» возобновит выбранные задачи при ближайшей проверке расписания.";
  if (state==="running") return "По кнопке «Пауза» агент завершит текущую проверку и остановится.";
  if (item.options && !item.options.some(o=>o.enabled)) return "Все задачи выключены. Выберите нужные задачи.";
  return "Агент ждёт следующего запуска. Пауза сохранится до нажатия «Старт».";
}

function element(name,text,cls) {
  const node = document.createElement(name);
  node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

export class AgentControls {
  items = [];
  inboxes = new Map();
  busy = new Set();
  errors = new Map();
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
    if (!this.visible || !this.online || this.busy.has(item.id) || !this.items.some(row=>row.id===item.id && row.state===item.state)) return;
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
      this.errors.set(item.id,"Изменение не подтверждено. Проверьте статус.");
    } finally {
      this.busy.delete(item.id);
      this.render();
      this.refresh();
    }
  }

  details(node,agent) {
    this.detail = {node,agent};
    this.render();
    if (!node.childElementCount) node.append(element("small","Только отчёты · управление агентом не подключено"));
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
    const signature = JSON.stringify([this.run,rows,reports,this.online,[...this.busy],[...this.errors]]);
    if (list.dataset.current === signature) return;
    list.dataset.current = signature;
    list.replaceChildren(...rows.map((item,index)=>this.row(item,reports[index])));
  }

  row(item,report) {
    const state = this.online ? item.state : "unavailable";
    if (item.type === "local") return this.localRow(item,state,report);
    const monitor = item.type==="monitor";
    const section = element("section","","agent-control");
    section.dataset.state = state;
    if (monitor) section.dataset.monitor = "";
    const info = element("div","");
    info.append(element("strong",item.name+" · "+labels[state]));
    const hint = item.type==="delegate" ?
      (item.synced ? item.provider+" · "+item.run : "Статус на доске не подтверждён") :
      state==="stopping" ? "Новые запуски отключены. Текущий проход завершается." :
      state==="unavailable" ? "Управление недоступно" :
      monitor ? monitorHint(state,item) :
      "Процесс HoloStark";
    info.append(element("small",this.errors.get(item.id)||hint));
    section.append(info);
    if (item.options) {
      const flags = element("div","","monitor-options");
      for (const option of item.options) {
        const toggle = element("button",option.label);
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
      const link = element("a","Вопросы и ответы");
      link.href = "#board?run="+encodeURIComponent(item.run);
      link.onclick = () => { this.openInbox = item.id; };
      section.append(link);
    }
    if (item.actions?.includes("send")) {
      const follow = element("button","Продолжить");
      follow.type = "button";
      follow.disabled = !this.online || this.busy.has(item.id);
      follow.onclick = () => this.followup(item);
      section.append(follow);
    }
    const active = state==="running" || state==="enabled";
    if (!["unavailable","stopping","starting"].includes(state) &&
        (!item.actions || item.actions.includes(active?"stop":"start"))) {
      const label = active ? (monitor?"Пауза":"Стоп") : (monitor?"Старт":item.type==="delegate"?"Повторить":"Запустить");
      const button = element("button",this.busy.has(item.id)?"Подождите…":label);
      button.type = "button";
      button.disabled = this.busy.has(item.id);
      button.setAttribute("aria-label",label+" · "+item.name);
      button.dataset.action = active?"stop":"start";
      button.onclick = () => this.change(item,{action:button.dataset.action});
      section.append(button);
    }
    if (monitor && report) {
      const details = element("details","","monitor-report");
      const title = report.state==="working" && state==="running" ? "Ход работы" : "Последний отчёт";
      const summary = element("summary",title+" · "+reportTime.format(report.ts));
      details.append(summary,element("small",report.note));
      section.append(details);
    }
    return section;
  }

  localRow(item,state,report) {
    const section = element("section","","agent-control");
    section.dataset.local = "";
    section.dataset.state = state;
    const info = element("div","","local-identity");
    info.append(element("strong",item.name),element("small",item.run+" / "+item.agent));
    const badge = element("span",state==="enabled"?"Готов к запуску":labels[state],"local-state");
    const outcome = element("div","","local-result");
    const error = this.errors.get(item.id);
    const label = report?.state==="working" ? "Ход работы" : "Последний отчёт";
    if (report && report.state!=="queued") {
      outcome.append(element("small",label+" · "+reportTime.format(report.ts)));
    }
    const hint = item.failed && report?.state!=="blocked" ? "Ошибка запуска. Проверьте agent.py." :
      report?.note || "Нажмите «Запустить» для первой проверки.";
    outcome.append(element("p",error || hint));
    if (error || item.failed || report?.state==="blocked") outcome.dataset.error = "";
    section.append(info,badge,outcome);
    const actions = element("div","","local-actions");
    function action(label,key,control) {
      const button = element("button",label);
      button.type = "button";
      button.dataset.action = key;
      button.disabled = control.busy.has(item.id);
      button.setAttribute("aria-label",label+" · "+item.name);
      button.onclick = () => control.change(item,{action:key});
      actions.append(button);
    }
    if (state==="enabled") action("Запустить","start",this);
    if (["enabled","running","starting"].includes(state)) action("Пауза","pause",this);
    if (state==="paused") action("Снять с паузы","resume",this);
    if (state==="stopping") actions.append(element("small","Завершает текущий проход перед паузой"));
    if (state==="paused") actions.append(element("small","Снятие паузы не запускает проверку"));
    section.append(actions);
    return section;
  }
}
