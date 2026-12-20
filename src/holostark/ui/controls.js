// Process lifecycle and the last reported work status are independent.
const labels = {
  enabled:"По расписанию", running:"Работает", stopping:"Завершает проход", paused:"На паузе",
  stopped:"Остановлен", failed:"Ошибка запуска или работы", done:"Завершён", unavailable:"Нет связи"
};

function element(name,text,cls) {
  const node = document.createElement(name);
  node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

export class AgentControls {
  items = [];
  busy = new Set();
  errors = new Map();
  online = false;

  constructor(get,feed) {
    this.get = get;
    this.feed = feed;
  }

  show(visible) {
    this.visible = visible;
    this.request?.abort();
    clearTimeout(this.timer);
    if (!visible) return;
    this.online = false;
    this.render();
    this.refresh();
  }

  select(run,tab) {
    this.run = run;
    this.tab = tab;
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
      this.items = items;
      this.online = true;
      for (const item of items) if (item.state!=="unavailable") this.errors.delete(item.id);
    } catch {
      if (!request.signal.aborted || request.signal.reason==="timeout") this.online = false;
    } finally {
      clearTimeout(timeout);
      if (this.visible && this.request === request) {
        this.render();
        this.timer = setTimeout(()=>this.refresh(),4000);
      }
    }
  }

  async change(item, action) {
    if (!this.visible || !this.online || this.busy.has(item.id) || !this.items.some(row=>row.id===item.id && row.state===item.state)) return;
    this.busy.add(item.id);
    this.errors.delete(item.id);
    this.request?.abort();
    clearTimeout(this.timer);
    this.render();
    try {
      const updated = await this.feed.request("/controls/"+encodeURIComponent(item.id),
        {action},AbortSignal.timeout(10000));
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
    const rows = this.items.filter(item=>!this.run || item.run===this.run);
    list.hidden = !["board","agents"].includes(this.tab) || !rows.length;
    if (!list.hidden) this.fill(list,rows);
    if (this.detail?.node.isConnected) {
      const {node,agent} = this.detail;
      const selected = this.items.filter(item=>item.run===agent.run && item.name===agent.callsign);
      if (selected.length) this.fill(node,selected);
    }
  }

  fill(list,rows) {
    const signature = JSON.stringify([rows,this.online,[...this.busy],[...this.errors]]);
    if (list.dataset.current === signature) return;
    list.dataset.current = signature;
    list.replaceChildren(...rows.map(item=>this.row(item)));
  }

  row(item) {
    const state = this.online ? item.state : "unavailable";
    const monitor = item.type==="monitor";
    const section = element("section","","agent-control");
    section.dataset.state = state;
    const info = element("div","");
    info.append(element("strong",item.name+" · "+labels[state]));
    const hint = state==="stopping" ? "Новые запуски отключены. Текущий проход завершается." :
      state==="unavailable" ? "Управление недоступно" :
      monitor ? (item.enabled?.length ? item.enabled.join(" · ") : "Управление расписанием") :
      "Процесс HoloStark";
    info.append(element("small",this.errors.get(item.id)||hint));
    section.append(info);
    if (!["unavailable","stopping"].includes(state)) {
      const active = state==="running" || state==="enabled";
      const label = active ? (monitor?"Пауза":"Стоп") : (monitor?"Возобновить":"Запустить");
      const button = element("button",this.busy.has(item.id)?"Подождите…":label);
      button.type = "button";
      button.disabled = this.busy.has(item.id);
      button.setAttribute("aria-label",label+" · "+item.name);
      button.dataset.action = active?"stop":"start";
      button.onclick = () => this.change(item,button.dataset.action);
      section.append(button);
    }
    return section;
  }
}
