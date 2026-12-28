// The panel reads only public, aggregate observations. Control and inbox permissions stay separate.
const labels = {
  ok:"В норме", owner:"Нужно участие", warning:"Есть замечания", error:"Сбой",
  unavailable:"Нет связи", timeout:"Нет ответа", invalid:"Ошибка данных", stale:"Данные устарели"
};
const stamp = new Intl.DateTimeFormat("ru-RU",{day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"});
const number = new Intl.NumberFormat("ru-RU",{maximumSignificantDigits:12});

function node(tag,text,cls) {
  const item = document.createElement(tag);
  if (text != null) item.textContent = text;
  if (cls) item.className = cls;
  return item;
}

export function condition(report) {
  if (report.error) return report.error;
  const levels = new Set(report.observation.findings.map(f=>f.level));
  return ["error","owner","warning"].find(level=>levels.has(level)) || "ok";
}

function render(report,detail) {
  const {name,run,agent,observation:sample,checked_ms:checked,error} = report;
  const level = condition(report);
  detail.dataset.level = level;
  const summary = detail.firstElementChild;
  const status = node("span",labels[level],"watch-state");
  const text = error && error!=="stale" ? "Не удалось получить свежие данные" :
    error ? "Последние доступные данные" : sample.summary;
  const time = node("time",stamp.format(sample?.observed_ms ?? checked));
  time.dateTime = new Date(sample?.observed_ms ?? checked).toISOString();
  summary.replaceChildren(node("strong",name),status,node("span",text,"watch-summary"),time);
  const body = detail.lastElementChild;
  body.replaceChildren(node("small",run+" / "+agent));
  if (!sample) return;
  if (!error && sample.findings.length) {
    const list = node("ul");
    for (const finding of sample.findings) {
      const row = node("li",finding.title);
      row.dataset.level = finding.level;
      list.append(row);
    }
    body.append(list);
  }
  if (sample.metrics.length) {
    const metrics = node("dl");
    for (const {label,value} of sample.metrics) {
      const pair = node("div");
      pair.append(node("dt",label),node("dd",typeof value==="number" ? number.format(value) : value));
      metrics.append(pair);
    }
    body.append(metrics);
  }
}

export class MonitorPanel {
  constructor(root,feed) {
    this.root = root;
    this.feed = feed;
    this.rows = new Map();
    this.scope = null;
  }

  select(visible,run,tab) {
    const scope = visible && ["board","agents"].includes(tab) ? run : null;
    if (scope===this.scope) return;
    this.scope = scope;
    this.request?.abort();
    clearTimeout(this.timer);
    this.rows.clear();
    this.root.replaceChildren();
    this.root.hidden = true;
    if (scope!==null) this.refresh();
  }

  async refresh() {
    const request = this.request = new AbortController();
    const timeout = setTimeout(()=>request.abort("timeout"),5000);
    const query = this.scope ? "?run="+encodeURIComponent(this.scope) : "";
    try {
      const data = await this.feed.request("/monitors"+query,null,request.signal);
      request.signal.throwIfAborted();
      this.update(data);
    } catch {
      if (this.request===request && this.scope!==null && this.rows.size) {
        const error = request.signal.reason==="timeout" ? "timeout" : "unavailable";
        this.update([...this.rows.values()].map(({report})=>({
          ...report, observation:null, checked_ms:Date.now(), error
        })));
      }
    } finally {
      clearTimeout(timeout);
      if (this.request===request && this.scope!==null) {
        this.timer = setTimeout(()=>this.refresh(),30000);
      }
    }
  }

  update(data) {
    const keep = new Set();
    for (const report of data) {
      if (this.scope && report.run!==this.scope) continue;
      const key = JSON.stringify([report.run,report.agent]);
      keep.add(key);
      let row = this.rows.get(key);
      if (!row) {
        const detail = node("details");
        detail.append(node("summary"),node("div",null,"watch-info"));
        this.root.append(detail);
        row = {detail};
        this.rows.set(key,row);
      }
      const signature = JSON.stringify(report);
      if (row.signature===signature) continue;
      render(report,row.detail);
      Object.assign(row,{report,signature});
    }
    for (const [key,row] of this.rows) if (!keep.has(key)) {
      row.detail.remove();
      this.rows.delete(key);
    }
    this.root.hidden = !this.rows.size;
  }
}
