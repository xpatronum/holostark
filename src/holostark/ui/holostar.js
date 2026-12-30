import {showArchive} from "./archive.js";
import {AgentControls} from "./controls.js";
import {Orbit} from "./orbit.js";

const states = new Map([
  ["queued","В очереди"], ["working","В работе"], ["blocked","Перепроверка"],
  ["done","Готово"], ["stopped","Остановлено"]
]);
const tabs = {board:"Обзор", tasks:"Все задачи", history:"История", agents:"Все агенты", messages:"Обсуждение"};
const date = new Intl.DateTimeFormat("ru-RU",{day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"});

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function link(label, tab, run = "") {
  const node = el("a",label);
  const params = new URLSearchParams({tab});
  if (run) params.set("run",run);
  node.href = "#board?" + params;
  return node;
}

function badge(item) {
  const node = el("span",states.get(item.state) || item.state,"status");
  node.dataset.state = item.state;
  return node;
}

function options(select, rows, current = "") {
  select.replaceChildren(...rows.map(([key,title]) => new Option(title,key)));
  if (rows.some(([key]) => key === current)) select.value = current;
}

class BoardFeed {
  constructor(token, native, receive, status) {
    this.headers = {"x-voice-token":token};
    this.native = native;
    this.receive = receive;
    this.status = status;
  }

  async request(path, data, signal) {
    const response = await fetch("/api/workspace" + path,{
      headers:{...this.headers, "Content-Type":"application/json"}, signal,
      method:data ? "POST" : "GET", body:data ? JSON.stringify(data) : undefined
    });
    if (response.status === 204) return null;
    const value = await response.json();
    if (!response.ok) throw Error(value.error || "Check the form fields and your connection.");
    return value;
  }

  stop() {
    clearTimeout(this.timer);
    this.controller?.abort();
  }

  start() {
    this.stop();
    const request = this.controller = new AbortController();
    this.poll(request.signal);
  }

  async poll(signal, revision) {
    let delay = this.native ? 50 : 4000;
    try {
      let data;
      if (this.native) {
        data = await this.request(revision ? "?after=" + encodeURIComponent(revision) : "",null,signal);
      } else {
        const res = await fetch("/api/board?timeline=true",{headers:this.headers,signal});
        if (!res.ok) throw Error("Нет связи с HoloStark.");
        data = await res.json();
        const signature = JSON.stringify(data);
        if (signature === revision) data = null;
        else revision = signature;
      }
      if (signal.aborted) return;
      if (!data) this.onIdle?.();
      if (data) {
        this.receive(data);
        if (this.native) revision = data.revision;
      }
      this.status(true);
    } catch (err) {
      if (signal.aborted) return;
      this.status(false,err.message);
      delay = 3500;
      revision = null;
    }
    if (!signal.aborted) this.timer = setTimeout(() => this.poll(signal,revision),delay);
  }
}

export class ProjectBoard {
  tab = "board";
  run = "";
  expanded = new Set();
  channels = [];
  favorites = new Set();
  drafts = new Map();
  data = {projects:[],cards:[],tasks:[],events:[]};

  constructor(get, token, native, controls, collaboration, MonitorPanel, localAgents) {
    this.host = get("holostar");
    this.native = native;
    this.collaboration = collaboration;
    this.editable = native || collaboration;
    this.localAgents = localAgents;
    this.root = this.host.attachShadow({mode:"open"});
    this.root.append(get("starTemplate").content.cloneNode(true));
    const $ = this.$ = id => this.root.getElementById(id);
    this.feed = new BoardFeed(token,native,data => this.receive(data),(ok,why) => this.status(ok,why));
    if (collaboration) this.feed.onIdle = () => {
      if (this.tab === "messages" && this.run) this.messages();
    };
    if (collaboration && MonitorPanel) this.monitors = new MonitorPanel($("agentMonitors"),this.feed);
    if (controls) {
      this.controls = new AgentControls($,this.feed);
      if (localAgents && $("newLocal")) {
        this.feed.onLocalResult = () => this.feed.start();
        $("newLocal").hidden = false;
        $("newLocal").onclick = () => this.newLocal();
        $("localHint").hidden = false;
        $("startPython").onclick = () => this.newLocal();
        $("startTelegram").onclick = () => this.newLocal("telegram");
        $("openTasks").hidden = true;
        for (const button of this.root.querySelectorAll('[data-tab="tasks"]')) button.hidden = true;
      }
      this.controls.followup = item => this.delegate(item);
      this.feed.request("/delegations",null,AbortSignal.timeout(6000)).then(config=>{
        if (!config.providers?.length) return;
        this.delegation = config;
        $("newAgent").hidden = false;
        $("newAgent").onclick = () => this.delegate();
      }).catch(()=>{ $("newAgent").hidden = true; });
    }
    this.map = new Orbit($,agent => this.details(agent));
    this.key = native ? "holostar.native.favorites" : "holostar.favorites";
    try { this.favorites = new Set(JSON.parse(localStorage.getItem(this.key) || "[]")); } catch {}
    $("hideRail").onclick = $("shade").onclick = () => this.menu(false);
    $("showRail").onclick = () => this.menu(true);
    new ResizeObserver(([entry]) => {
      if (!entry.contentRect.width) return;
      const narrow = entry.contentRect.width <= 880;
      if (this.narrow !== narrow) this.menu(!narrow);
      this.narrow = narrow;
    }).observe(this.host);
    $("search").onclick = $("quickSearch").onclick = () => this.search();
    $("addProject").onclick = $("newProject").onclick = () => this.create("projects");
    $("newChannel").onclick = () => this.create("channels");
    $("newTask").onclick = () => this.editable ? this.create("tasks") : this.addTask?.(this.run);
    $("star").onclick = () => {
      const id = this.project.id;
      if (!this.favorites.delete(id)) this.favorites.add(id);
      try { localStorage.setItem(this.key, JSON.stringify([...this.favorites])); } catch {}
      this.render();
    };
    $("copy").onclick = async () => {
      try {
        await navigator.clipboard.writeText(this.run);
        $("copy").textContent = "RUN скопирован";
      } catch { $("copy").textContent = this.run; }
    };
    $("openTasks").onclick = () => this.navigate("tasks");
    $("eventLog").onclick = () => this.navigate("history");
    $("openHistory").onclick = $("eventLog").onclick;
    if (collaboration) {
      $("openHistory").lastChild.textContent = " Запуски";
      $("openHistory").onclick = () => showArchive(this.modal("Запуски"),this.feed,this.agents,badge,this.run);
    }
    $("cards").onclick = () => { this.kanban = false; this.members(); };
    $("lanes").onclick = () => { this.kanban = true; this.members(); };
    $("close").onclick = () => $("sheet").close();
    $("channel").onchange = () => this.navigate("messages",$("channel").value);
    $("message").oninput = () => this.drafts.set(this.run,$("message").value);
    $("compose").onsubmit = e => { e.preventDefault(); this.send(); };
    for (const tab of this.root.querySelectorAll(".tabs button")) tab.onclick = () => this.navigate(tab.dataset.tab);
    this.root.addEventListener("click", e => {
      if (e.target.closest("a") && this.narrow) this.menu(false);
    });
    document.addEventListener("keydown", e => {
      if (this.host.hidden || $("sheet").open) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        this.search();
      }
      if (e.key === "Escape") {
        this.map.expand(false);
        if (this.narrow) this.menu(false);
      }
    });
    document.addEventListener("visibilitychange", () => this.sync());
  }

  menu(open) {
    this.$("shell").classList.toggle("menu",open);
    this.$("rail").inert = !open;
    this.$("showRail").setAttribute("aria-expanded",String(open));
  }

  navigate(tab, run = this.run) {
    if (tab === "messages" && !run) run = this.channels[0]?.run;
    location.hash = link("",tab,run).hash;
  }

  focusProject(id) {
    if (!this.channels.length) {
      this.pendingProject = id;
      return;
    }
    const channel = this.channels.find(c => c.project.id === id);
    if (!id || channel) this.navigate("board",channel?.run || "");
  }

  route(visible) {
    const query = location.hash.split("?")[1];
    if (!visible && this.host.hidden) return;
    const changed = visible === this.host.hidden;
    this.host.hidden = !visible;
    this.$("sheet").close();
    this.map.expand(false);
    this.thread?.abort();
    if (visible) {
      const args = new URLSearchParams(query);
      this.tab = Object.hasOwn(tabs,args.get("tab")) ? args.get("tab") : "board";
      if (this.localAgents && this.tab === "tasks") this.tab = "agents";
      this.run = args.get("run") || "";
      if (this.tab === "messages" && (!this.editable || !this.run)) this.tab = "board";
      this.$("recipient").replaceChildren();
      this.$("copy").textContent = "Скопировать RUN";
      this.$("pane").scrollTop = 0;
      this.$("posts").replaceChildren();
      this.$("message").value = this.drafts.get(this.run) || "";
      this.$("postStatus").textContent = "";
      this.render();
    }
    if (changed) this.sync();
    else this.monitors?.select(visible && !document.hidden,this.run,this.tab);
  }

  sync() {
    this.monitors?.select(!this.host.hidden && !document.hidden,this.run,this.tab);
    this.controls?.show(!this.host.hidden && !document.hidden);
    if (this.host.hidden || document.hidden) {
      this.feed.stop();
      this.thread?.abort();
      return;
    }
    this.feed.start();
  }

  status(ok, reason) {
    const $ = this.$;
    $("connection").textContent = ok ? "Синхронизировано" : "Нет синхронизации";
    $("connection").classList.toggle("online",ok);
    $("warning").hidden = ok;
    $("warning").textContent = ok ? "" : (reason || "Проекты недоступны.") + " Повторное подключение…";
  }

  receive(data) {
    this.data = data;
    this.channels = data.projects.flatMap(p => p.chats.map(c => ({...c,project:p})));
    this.channels.sort((a,b) => a.project.title.localeCompare(b.project.title,"ru"));
    this.onProjects?.(data.projects);
    if (this.pendingProject !== undefined) {
      this.focusProject(this.pendingProject);
      this.pendingProject = undefined;
    }
    if (this.run && !this.channels.some(c => c.run === this.run)) {
      this.navigate("board","");
      return;
    }
    this.render();
  }

  render() {
    const $ = this.$, {projects,cards,tasks,events} = this.data;
    const channel = this.channels.find(c => c.run === this.run);
    this.project = channel?.project;
    const selected = item => !this.run || item.run === this.run;
    this.agents = cards.filter(selected);
    this.tasks = tasks.filter(selected);
    const timeline = events.filter(selected);
    const active = this.tasks.filter(item => !["done","stopped"].includes(item.state));
    $("total").textContent = active.length;
    $("title").textContent = channel?.title || tabs[this.tab];
    $("crumbs").replaceChildren(link("HoloStark","board"));
    if (channel) $("crumbs").append(el("span",channel.project.title),el("span",channel.title));
    else $("crumbs").append(el("span",tabs[this.tab]));
    $("star").hidden = !channel;
    $("star").setAttribute("aria-pressed",String(this.favorites.has(this.project?.id)));
    $("star").setAttribute("aria-label",this.favorites.has(this.project?.id) ? "Убрать из избранного" : "Добавить в избранное");
    $("addProject").hidden = !this.editable;
    $("newProject").hidden = !this.editable || !!channel;
    $("newChannel").hidden = !this.editable || !channel;
    $("newTask").hidden = (!this.editable && !this.addTask) || !projects.length;
    $("copy").hidden = !channel;
    $("readonly").hidden = this.editable || !!this.addTask || !!this.localAgents;
    for (const button of this.root.querySelectorAll("[data-tab]")) {
      const section = button.dataset.tab;
      if (section === "messages") button.hidden = !this.editable || !projects.length;
      const active = this.tab === section && (!channel || button.tagName === "BUTTON");
      if (active) button.setAttribute("aria-current","page");
      else button.removeAttribute("aria-current");
    }
    this.controls?.select(this.run,this.tab,cards);
    this.sidebar(projects);
    $("summary").replaceChildren();
    for (const [state,label] of [["working","working"],["blocked",this.localAgents?"blocked":"in review"],["done","done"]]) {
      const metric = el("span",this.agents.filter(a => a.state === state).length + " " + label,"status");
      metric.dataset.state = state;
      $("summary").append(metric);
    }
    const empty = this.localAgents && !cards.length && ["board","agents"].includes(this.tab);
    if ($("firstAgent")) $("firstAgent").hidden = !empty;
    $("board").hidden = this.tab !== "board" || !!empty;
    $("team").hidden = !!this.localAgents || !["board","agents"].includes(this.tab);
    $("history").hidden = this.tab !== "history";
    $("tasks").hidden = this.tab !== "tasks";
    $("discussion").hidden = this.tab !== "messages" || !this.editable;
    if (!$("board").hidden) {
      this.map.show(this.agents,this.run);
      $("progress").textContent = "Готово " + this.agents.filter(a => a.state === "done").length + " из " + this.agents.length;
      this.history($("timeline"),timeline.slice(0,30));
    }
    if (!$("team").hidden) this.members();
    if (this.tab === "history") this.history($("history"),timeline);
    if (this.tab === "tasks") this.columns($("tasks"),this.tasks);
    if (this.tab === "messages" && this.editable && channel) this.messages();
  }

  sidebar(projects) {
    const $ = this.$, list = $("projectList");
    const scroll = list.scrollTop;
    list.replaceChildren();
    for (const favorite of [true,false]) {
      const group = projects.filter(p => this.favorites.has(p.id) === favorite);
      if (!group.length && favorite) continue;
      list.append(el("h3",favorite ? "Избранное" : "Проекты"));
      for (const project of group) {
        const row = el("details");
        row.open = this.expanded.has(project.id) || project === this.project;
        row.ontoggle = () => {
          if (!row.isConnected) return;
          if (row.open) this.expanded.add(project.id);
          else this.expanded.delete(project.id);
        };
        const summary = el("summary");
        const initial = el("b",project.title[0].toUpperCase());
        initial.dataset.color = project.id.charCodeAt(0) % 6;
        summary.append(initial,el("span",project.title));
        row.append(summary);
        for (const chat of project.chats) {
          const a = link(chat.title,"board",chat.run);
          a.className = "channel";
          if (chat.run === this.run) a.setAttribute("aria-current","page");
          row.append(a);
        }
        if (this.editable) {
          const add = el("button","＋ Новый канал","channel-add");
          add.onclick = () => this.create("channels",project);
          row.append(add);
        }
        list.append(row);
      }
      if (!group.length) list.append(el("p","Нет проектов","muted"));
    }
    list.scrollTop = scroll;
  }

  history(container, events) {
    const scroll = container.scrollTop;
    container.replaceChildren();
    for (const event of events) {
      const line = el("article"), top = el("div");
      const name = event.callsign || event.agent || event.owner || "Задача";
      top.append(el("b",name),badge(event),el("time",date.format(event.ts)));
      line.append(top,el("p",event.note || event.title));
      container.append(line);
    }
    if (!events.length) {
      const empty = el("div",null,"empty");
      empty.append(el("strong","Событий пока нет"),el("p",this.editable && !this.data.projects.length ?
        "Создайте проект, чтобы добавить первую задачу." : "Здесь появятся изменения задач и статусы агентов."));
      container.append(empty);
    }
    container.scrollTop = scroll;
  }

  members() {
    const $ = this.$;
    $("size").textContent = String(this.agents.length).padStart(2,"0");
    $("cards").setAttribute("aria-pressed",String(!this.kanban));
    $("lanes").setAttribute("aria-pressed",String(!!this.kanban));
    if (this.kanban) this.columns($("members"),this.agents);
    else {
      $("members").className = "grid";
      $("members").replaceChildren(...this.agents.map(item => this.card(item)));
      if (!this.agents.length) $("members").append(el("p","Пока нет агентов","muted"));
    }
  }

  columns(node, items) {
    node.className = "columns";
    node.replaceChildren();
    for (const [state,name] of states) {
      const rows = items.filter(item => item.state === state);
      if (state === "stopped" && !rows.length) continue;
      const column = el("section");
      column.append(badge({state}),el("small",rows.length),...rows.map(item => this.card(item)));
      node.append(column);
    }
  }

  card(item) {
    const card = el("button",null,"card");
    card.append(badge(item),el("strong",item.title));
    const c = this.channels.find(c => c.run === item.run);
    card.append(el("small",[item.callsign || item.owner || item.agent, c?.project.title,c?.title].filter(Boolean).join(" / ")));
    card.onclick = () => this.details(item);
    return card;
  }

  modal(title, save, label="Сохранить") {
    const $ = this.$;
    $("sheet").removeAttribute("lang");
    $("caption").textContent = title;
    $("error").textContent = "";
    $("fields").replaceChildren();
    $("save").textContent = label;
    $("save").hidden = !save;
    $("save").disabled = false;
    $("sheet").oncancel = event => { if ($("save").disabled) event.preventDefault(); };
    $("close").disabled = false;
    const submit = async event => {
      event.preventDefault();
      if (!save || $("save").disabled) return;
      $("save").disabled = $("close").disabled = true;
      try {
        const target = await save();
        if ($("editor").onsubmit !== submit || !$("sheet").open) return;
        $("sheet").close();
        if (target) this.navigate("board",target);
        if (!this.host.hidden && !document.hidden) this.feed.start();
      } catch (err) {
        if ($("editor").onsubmit === submit) $("error").textContent = err.message;
      } finally {
        if ($("editor").onsubmit === submit) $("save").disabled = $("close").disabled = false;
      }
    };
    $("editor").onsubmit = submit;
    $("sheet").showModal();
    return $("fields");
  }

  field(label, type, maxLength) {
    const group = el("label",label), input = el(type);
    if (maxLength) input.maxLength = maxLength;
    group.append(input);
    this.$("fields").append(group);
    return input;
  }

  newLocal(initial="basic") {
    const fields = this.modal("New agent", async () => {
      const body = {name:id.value,run:run.value,title:title.value.trim() || id.value,template:template.value};
      const created = await this.feed.request("/local-agents",body,AbortSignal.timeout(10000));
      this.controls.refresh();
      return created.run;
    },"Create agent");
    this.$("sheet").lang = "en";
    const template = this.field("Template","select");
    options(template,[["basic","Custom Python"],["telegram","Telegram channels"]],initial);
    const id = this.field("Agent ID","input",80);
    const title = this.field("Display name","input",80);
    const run = this.field("Project channel (RUN)","input",80);
    run.value = this.run || "demo";
    for (const input of [id,run]) {
      input.required = true;
      input.pattern = "[A-Za-z0-9_][A-Za-z0-9_.\\-]{0,79}";
      input.title = "Use letters A–Z, digits or underscores. Dots and hyphens are allowed after the first character.";
      input.spellcheck = false;
    }
    const preview = el("div",null,"local-preview");
    const path = el("code"), help = el("p");
    preview.append(path,help);
    fields.append(preview);
    const refresh = () => {
      const telegram = template.value === "telegram";
      id.placeholder = telegram ? "news" : "hello";
      title.placeholder = id.value || id.placeholder;
      path.textContent = (id.value || id.placeholder) + "/agent.py";
      help.textContent = telegram ?
        "The first run checks sample posts. For live channels, configure channels.json and save a dedicated bot token in bot.token." :
        "The sample prints a greeting. Edit check() to add your own logic. Select Run for one check.";
    };
    template.onchange = id.oninput = refresh;
    refresh();
    id.focus();
  }

  delegate(item) {
    let title, provider;
    const fields = this.modal(item ? "Продолжить работу" : "Новое поручение", async () => {
      const text = body.value.trim();
      if (!text || (!item && !title.value.trim())) throw Error("Заполните поля поручения.");
      const path = item ? "/controls/"+encodeURIComponent(item.id)+"/message" : "/delegations";
      const data = item ? {message:text} : {title:title.value.trim(),provider:provider.value,task:text};
      const created = await this.feed.request(path,data,AbortSignal.timeout(15000));
      this.controls.refresh();
      return created.run;
    },item?"Отправить":"Запустить");
    if (item) fields.append(el("strong",item.name));
    else {
      title = this.field("Название работы","input",80);
      title.required = true;
      provider = this.field("Исполнитель","select");
      for (const id of this.delegation.providers) provider.append(new Option(id==="codex"?"Codex":"Hermes",id));
    }
    const body = this.field(item?"Сообщение агенту":"Задание","textarea",4000);
    body.required = true;
    fields.append(el("small","Отчёт будет доступен в канале "+(item?.run || this.delegation.run)+"."));
    (title || body).focus();
  }

  create(kind, project) {
    const task = kind === "tasks";
    const names = {projects:"Новый проект",channels:"Новый канал",tasks:"Новая задача"};
    const projectId = project?.id || this.project?.id;
    let run, body, agent;
    this.modal(names[kind], async () => {
      const data = {title:title.value.trim()};
      if (!data.title) throw Error("Укажите название.");
      if (kind === "channels") data.project = projectId;
      if (task) Object.assign(data,{run:run.value,body:body.value.trim() || null,agent:agent.value || null});
      const created = await this.feed.request("/" + kind,data,AbortSignal.timeout(9000));
      return task ? null : (created.run || created.id);
    },"Создать");
    const title = this.field("Название","input",task ? 140 : 80);
    title.required = true;
    title.focus();
    if (task) {
      run = this.field("Проект и канал","select");
      options(run,this.channelOptions(),this.run);
      agent = this.field("Исполнитель","select");
      run.onchange = () => options(agent,[["","Без исполнителя"],...this.people(run.value)]);
      run.onchange();
      body = this.field("Описание","textarea",1600);
    }
  }

  details(item) {
    const edit = this.native && !item.callsign;
    let state;
    const fields = this.modal(item.callsign || "Задача",edit ? async () => {
      if (state.value !== item.state) {
        const {id,run,revision} = item;
        await this.feed.request("/tasks/move",{id,run,revision,state:state.value},AbortSignal.timeout(9000));
      }
    } : null);
    fields.append(el("strong",item.title));
    if (item.body || item.note) fields.append(el("p",item.body || item.note));
    if (edit) {
      state = this.field("Статус","select");
      options(state,[...states],item.state);
    } else fields.append(badge(item));
    const c = this.channels.find(c => c.run === item.run);
    fields.append(el("small",[item.role || item.agent, date.format(item.ts)].filter(Boolean).join(" · ")));
    if (c) fields.append(link(c.project.title + " / " + c.title,"board",item.run));
    if (item.callsign && this.controls) {
      const controls = el("div");
      fields.append(controls);
      this.controls.details(controls,item);
    }
    if (item.callsign && item.agent && this.collaboration) {
      const reports = el("button","Отчёты агента");
      reports.type = "button";
      reports.onclick = () => {
        reports.remove();
        showArchive(fields,this.feed,this.agents,badge,item.run,item.agent);
      };
      fields.append(reports);
    }
    if (item.callsign && this.editable) {
      const message = el("button","Написать агенту");
      message.type = "button";
      message.onclick = () => {
        this.recipient = item.agent;
        this.$("sheet").close();
        this.navigate("messages",item.run);
      };
      fields.append(message);
    }
  }

  search() {
    const fields = this.modal("Поиск");
    const input = this.field("Проекты, каналы, агенты и задачи","input",120);
    const results = el("div",null,"hits");
    fields.append(results);
    const items = this.channels.map(c => [c.project.title + " / " + c.title,"board",c.run]);
    for (const a of this.data.cards) items.push([a.callsign + " · " + a.title,"agents",a.run]);
    for (const task of this.data.tasks) items.push([task.title,"tasks",task.run]);
    input.oninput = () => {
      const query = input.value.trim().toLowerCase();
      const hits = items.filter(([title]) => title.toLowerCase().includes(query)).slice(0,40);
      results.replaceChildren(...hits.map(([title,tab,run]) => link(title,tab,run)));
      if (!hits.length) results.append(el("p","Ничего не найдено","muted"));
    };
    results.onclick = () => this.$("sheet").close();
    input.oninput();
    input.focus();
  }

  channelOptions() {
    return this.channels.map(c => [c.run,c.project.title + " / " + c.title]);
  }

  people(run) {
    return this.data.cards.filter(a => a.run === run && a.agent).map(a => [a.agent,a.callsign]);
  }

  async messages() {
    const $ = this.$, log = $("posts");
    options($("channel"),this.channelOptions(),this.run);
    options($("recipient"),[["","Всем"],...this.people(this.run)],this.recipient ?? $("recipient").value);
    this.recipient = null;
    this.thread?.abort();
    const {signal} = this.thread = new AbortController();
    try {
      const posts = await this.feed.request("/messages?run=" + encodeURIComponent(this.run),null,signal);
      if (signal.aborted) return;
      const bottom = log.scrollHeight - log.clientHeight - log.scrollTop < 50;
      log.replaceChildren();
      for (const post of posts) {
        const block = el("article");
        const name = post.author + (post.agent ? " → " + post.agent : "");
        block.append(el("b",name),el("time",date.format(post.ts)),el("p",post.text));
        log.append(block);
      }
      if (!posts.length) log.append(el("p","В этом канале пока нет сообщений.","muted"));
      if (bottom) log.scrollTop = log.scrollHeight;
    } catch {
      if (!signal.aborted) $("postStatus").textContent = "Не удалось загрузить обсуждение.";
    }
  }

  async send() {
    const $ = this.$, run = this.run, text = $("message").value.trim();
    const button = $("compose").querySelector("button");
    if (button.disabled || !run || !text) return;
    button.disabled = true;
    try {
      await this.feed.request("/messages",{run,text,agent:$("recipient").value || null},AbortSignal.timeout(9000));
      if (this.drafts.get(run)?.trim() === text) {
        this.drafts.delete(run);
        if (this.run === run) $("message").value = "";
      }
      if (this.run === run) $("postStatus").textContent = "";
      if (!this.host.hidden && !document.hidden) this.feed.start();
    } catch {
      if (this.run === run) $("postStatus").textContent = "Отправка не подтверждена. Проверьте обсуждение перед повтором.";
    } finally {
      button.disabled = false;
    }
  }
}
