import {bind, label, language, locale, localize, onLanguageChange, setLanguage, t} from "./i18n.js";
import {showArchive} from "./archive.js";
import {AgentControls} from "./controls.js";
import {AgentCatalogView} from "./catalog.js";
import {Orbit} from "./orbit.js";
import {BoardFeed} from "./workspace.js";
import {badge, BoardError, boardMessage, channelPath, channelTitle, date, el, link, options, roleLabel, states} from "./board-view.js";
import {openQuestion, renderInbox} from "./board-tasks.js";
import {ActivityBoard, roster} from "./activity.js";
import {ExecutionView} from "./executions.js";
import {LiveStatus} from "./live-status.js";

const tabs = () => ({
  board:t("Обзор","Overview"), tasks:t("Все задачи","All tasks"), history:t("История","History"),
  agents:t("Все агенты","All agents"), messages:t("Обсуждение","Discussion"),
  questions:t("Вопросы агентов","Agent questions"), map:t("Карта агентов","Agent map")});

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
    this.catalog = new AgentCatalogView(this);
    this.controls = new AgentControls($,this.feed,{manual:controls,catalog:this.catalog});
    if (controls) {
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
    this.executions = new ExecutionView(this);
    this.overview = new ActivityBoard(this);
    if (native) this.live = new LiveStatus(this);
    $("shell").classList.toggle("native",native);
    $("openMap").hidden = $("navQuestions").hidden = !native;
    if (native) $("crumbs").after(this.root.querySelector(".heading"));
    if (!native) {
      $("homeTab").lastChild.textContent = " Карта";
      $("homeTab").dataset.en = "Map";
    }
    $("sheet").onclose = () => {
      if (!$("sheet").open) {
        this.catalog.close();
        this.executions.close();
      }
    };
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
      this.live?.resize(entry.contentRect.width);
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
        label($("copy"),"ID канала скопирован","Channel ID copied");
      } catch { label($("copy"),this.run,this.run); }
    };
    $("openTasks").onclick = () => this.navigate("tasks");
    $("eventLog").onclick = () => this.navigate("history");
    $("openHistory").onclick = $("eventLog").onclick;
    if (collaboration) {
      $("openHistory").lastChild.textContent = " Запуски";
      $("openHistory").dataset.en = "Runs";
      $("openHistory").onclick = () => showArchive(this.modal(() => t("Запуски","Runs")),this.feed,this.agents,badge,this.run);
    }
    $("cards").onclick = () => { this.kanban = false; this.render(); };
    $("lanes").onclick = () => { this.kanban = true; this.render(); };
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
        this.live?.dismiss();
        this.map.expand(false);
        if (this.narrow) this.menu(false);
      }
    });
    document.addEventListener("visibilitychange", () => this.sync());
    for (const button of $("boardLanguages").children) {
      button.onclick = () => setLanguage(button.lang);
      bind(button,() => String(language() === button.lang),"aria-pressed");
    }
    localize(this.root);
    label($("connection"),"Синхронизация","Syncing");
    onLanguageChange(() => {
      localize(this.root);
      this.monitors?.localize?.();
      this.updateProjects();
      this.render(true);
    });
  }

  menu(open) {
    this.$("shell").classList.toggle("menu",open);
    this.$("rail").inert = !open || !!this.live?.drawer;
    this.$("showRail").setAttribute("aria-expanded",String(open));
  }

  navigate(tab, run = this.run) {
    if (tab === "messages" && !run && this.channels.length === 1) run = this.channels[0].run;
    location.hash = link("",tab,run).hash;
  }

  route(visible) {
    const query = location.hash.split("?")[1];
    if (!visible && this.host.hidden) return;
    const changed = visible === this.host.hidden;
    this.host.hidden = !visible;
    this.live?.dismiss();
    this.$("sheet").close();
    this.pendingTrace = null;
    this.map.expand(false);
    this.thread?.abort();
    if (visible) {
      const args = new URLSearchParams(query);
      this.tab = Object.hasOwn(tabs(),args.get("tab")) ? args.get("tab") : "board";
      if (["questions","map"].includes(this.tab) && !this.native) this.tab = "board";
      if (this.localAgents && this.tab === "tasks") this.tab = "agents";
      this.run = args.get("run") || "";
      if (this.editable && this.run && args.get("trace")) this.pendingTrace = args.get("trace");
      if (this.tab === "messages" && !this.editable) this.tab = "board";
      this.$("recipient").replaceChildren();
      label(this.$("copy"),"Скопировать ID канала","Copy channel ID");
      this.$("pane").scrollTop = 0;
      this.$("posts").replaceChildren();
      this.$("message").value = this.drafts.get(this.run) || "";
      label(this.$("postStatus"),"","");
      this.render();
      this.openPendingTrace();
    }
    if (changed) this.sync();
    else this.monitors?.select(visible && !document.hidden && this.tab!=="agents",this.run,this.tab);
  }

  openPendingTrace() {
    if (!this.pendingTrace || !this.data.supports_traces || !this.channels.some(row => row.run === this.run)) return;
    const execution = this.pendingTrace;
    this.pendingTrace = null;
    history.replaceState(history.state,"",link("",this.tab,this.run).hash);
    this.executions.trace({run:this.run,execution});
  }

  sync() {
    this.live?.sync();
    this.monitors?.select(!this.host.hidden && !document.hidden && this.tab!=="agents",this.run,this.tab);
    this.controls?.show(!this.host.hidden && !document.hidden);
    if (this.host.hidden || document.hidden) {
      this.feed.stop();
      this.thread?.abort();
      return;
    }
    this.feed.start();
  }

  status(ok, reason) {
    this.live?.connected(ok);
    const $ = this.$;
    const status = () => ok ? t("Синхронизировано","Synced") : t("Нет синхронизации","Out of sync");
    bind($("connection"),status);
    bind($("connection"),status,"title");
    $("connection").classList.toggle("online",ok);
    $("warning").hidden = ok;
    bind($("warning"),() => ok ? "" : (reason ? boardMessage(reason) : t("Проекты недоступны.","Projects unavailable.")) +
      t(" Повторное подключение…"," Reconnecting…"));
  }

  receive(data) {
    const readings = data.board_revision && data.board_revision === this.data.board_revision;
    this.data = data;
    this.roster = roster(data);
    this.executions.refresh(this.roster);
    if (readings && this.native && !["agents","map"].includes(this.tab)) {
      this.agents = this.roster.filter(row => !this.run || row.run === this.run);
      if (this.tab === "board") this.overview.render(true);
      this.live?.update();
      return;
    }
    this.updateProjects();
    if (this.run && !this.channels.some(c => c.run === this.run)) {
      this.navigate("board","");
      return;
    }
    this.render();
    this.openPendingTrace();
  }

  updateProjects() {
    const {projects} = this.data;
    // Only the SDK's built-in local project has a generated name.
    const local = this.localAgents && projects.find(p => p.id === "local");
    if (local) local.title = t("Локальные агенты","Local agents");
    this.channels = projects.flatMap(p => p.chats.map(c => ({...c,project:p})));
    this.channels.sort((a,b) => a.project.title.localeCompare(b.project.title,locale()));
    this.onProjects?.(projects);
  }

  render(localizing = false) {
    const $ = this.$, {projects,tasks,events} = this.data;
    const channel = this.channels.find(c => c.run === this.run);
    this.project = channel?.project;
    const selected = item => !this.run || item.run === this.run;
    this.agents = (this.roster || []).filter(selected);
    this.tasks = tasks.filter(item => selected(item) && !item.question_key);
    const questions = tasks.filter(item => selected(item) && item.question_key);
    const pending = questions.filter(item => item.state === "blocked");
    $("pending").textContent = pending.length;
    const allPending = tasks.filter(task => task.question_key && task.state === "blocked").length;
    $("navPending").hidden = !allPending;
    $("navPending").textContent = allPending;
    $("shell").classList.toggle("scoped",!!channel);
    $("openQuestions").classList.toggle("attention",pending.length > 0);
    $("openQuestions").hidden = !this.native;
    const timeline = events.filter(selected);
    const active = this.tasks.filter(item => !["done","stopped"].includes(item.state));
    $("total").textContent = active.length;
    const inbox = this.tab === "questions";
    const overview = this.tab === "board" && this.native;
    const empty = this.localAgents && !this.data.cards.length && this.tab === "board";
    const map = !empty && (this.tab === "map" || (this.tab === "board" && !this.native));
    if (this.tab!=="agents") {
      $("firstAgent").hidden = !empty;
      $("team").hidden = !!this.localAgents || !map;
    }
    $("title").textContent = channel?.project.title || (overview ? t("Проекты","Projects") : tabs()[this.tab]);
    $("channelName").hidden = !this.native || !channel || this.project.chats.length === 1;
    $("channelName").textContent = channelTitle(channel) || "";
    $("crumbs").replaceChildren(link("HoloStark","board"));
    if (channel) $("crumbs").append(el("span",channel.project.title),el("span",channelTitle(channel)));
    else $("crumbs").append(el("span",tabs()[this.tab]));
    $("star").hidden = !channel;
    $("star").setAttribute("aria-pressed",String(this.favorites.has(this.project?.id)));
    $("star").setAttribute("aria-label",this.favorites.has(this.project?.id) ?
      t("Убрать из избранного","Remove from favorites") : t("Добавить в избранное","Add to favorites"));
    $("addProject").hidden = !this.editable;
    $("newProject").hidden = inbox || !this.editable || !!channel;
    $("newChannel").hidden = inbox || !this.editable || !channel;
    $("newTask").hidden = inbox || (!this.editable && !this.addTask) || !projects.length;
    $("copy").hidden = inbox || !channel;
    $("readonly").hidden = this.editable || !!this.addTask || !!this.localAgents;
    for (const button of this.root.querySelectorAll("[data-tab]")) {
      const section = button.dataset.tab;
      if (section === "messages") button.hidden = !this.editable || !projects.length || (!this.native && button.id === "navMessages");
      const active = this.tab === section && (!channel || button.tagName === "BUTTON");
      if (active) button.setAttribute("aria-current","page");
      else button.removeAttribute("aria-current");
    }
    this.controls?.select(this.run,this.tab,this.data.cards);
    this.sidebar(projects);
    if (this.tab!=="agents" || this.kanban) this.summary();
    $("overview").hidden = !overview;
    if (overview) this.overview.render();
    $("board").hidden = !map;
    $("history").hidden = this.tab !== "history";
    $("tasks").hidden = this.tab !== "tasks";
    $("questions").hidden = !inbox;
    if (inbox) this.inbox(questions,pending);
    const messages = this.tab === "messages" && this.editable;
    $("discussion").hidden = !messages || !channel;
    $("chooseChannel").hidden = !messages || !!channel;
    if (!$("chooseChannel").hidden) {
      $("chooseChannel").replaceChildren(el("h2",t("Выберите обсуждение","Choose a discussion")),
        ...this.channelOptions().map(([run,name]) => link(name,"messages",run)));
    }
    if (map) {
      this.map.show(this.agents,this.run);
      $("progress").textContent = t("Готово ","Done ") + this.agents.filter(a => a.state === "done").length +
        t(" из "," of ") + this.agents.length;
      this.history($("timeline"),timeline.slice(0,30));
    }
    if (this.tab==="agents" || !$("team").hidden) this.members();
    if (this.tab === "history") this.history($("history"),timeline);
    if (this.tab === "tasks") this.columns($("tasks"),this.tasks);
    if (messages && channel && !localizing) this.messages();
    this.live?.update();
  }

  sidebar(projects) {
    const $ = this.$, list = $("projectList");
    const scroll = list.scrollTop;
    list.replaceChildren();
    for (const favorite of [true,false]) {
      const group = projects.filter(p => this.favorites.has(p.id) === favorite);
      if (!group.length && favorite) continue;
      list.append(el("h3",favorite ? t("Избранное","Favorites") : t("Проекты","Projects")));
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
        if (this.native && project.chats.length === 1) {
          const direct = link("","board",project.chats[0].run);
          direct.className = "direct-project";
          direct.append(initial,el("span",project.title));
          if (project === this.project) direct.setAttribute("aria-current","page");
          list.append(direct);
          continue;
        }
        summary.append(initial,el("span",project.title));
        row.append(summary);
        for (const chat of project.chats) {
          const a = link(channelTitle(chat,project),"board",chat.run);
          a.className = "channel";
          if (chat.run === this.run) a.setAttribute("aria-current","page");
          row.append(a);
        }
        if (this.editable) {
          const add = el("button",t("＋ Новый канал","＋ New channel"),"channel-add");
          add.onclick = () => this.create("channels",project);
          row.append(add);
        }
        list.append(row);
      }
      if (!group.length) list.append(el("p",t("Нет проектов","No projects"),"muted"));
    }
    list.scrollTop = scroll;
  }

  history(container, events) {
    const scroll = container.scrollTop;
    container.replaceChildren();
    for (const event of events) {
      const line = el("article"), top = el("div");
      const name = event.callsign || event.agent || event.owner || t("Задача","Task");
      top.append(el("b",name),badge(event),el("time",date.format(event.ts)));
      line.append(top,el("p",event.note || event.title));
      container.append(line);
    }
    if (!events.length) {
      const empty = el("div",null,"empty");
      empty.append(el("strong",t("Событий пока нет","No events yet")),el("p",this.editable && !this.data.projects.length ?
        t("Создайте проект, чтобы добавить первую задачу.","Create a project to add your first task.") :
        t("Здесь появятся изменения задач и статусы агентов.","Task updates and agent statuses will appear here.")));
      container.append(empty);
    }
    container.scrollTop = scroll;
  }

  summary() {
    const node = this.$("summary");
    const tasks = this.tab === "tasks" || this.tab === "messages";
    const rows = tasks ? this.tasks : this.agents;
    node.replaceChildren();
    if (["questions","board","messages"].includes(this.tab) && this.native) return;
    for (const [state,label] of states) {
      if (state === "stopped" || (!tasks && state === "queued")) continue;
      const metric = el("span",rows.filter(row => row.state === state).length + " " + label().toLowerCase(),"status");
      metric.dataset.state = state;
      node.append(metric);
    }
  }

  members() {
    const $ = this.$;
    const catalog = this.tab==="agents" && !this.kanban;
    $("catalog").hidden = !catalog;
    $("members").hidden = catalog;
    $("size").textContent = String(catalog ? this.catalog.count : this.agents.length).padStart(2,"0");
    $("cards").setAttribute("aria-pressed",String(!this.kanban));
    $("lanes").setAttribute("aria-pressed",String(!!this.kanban));
    if (catalog) return;
    if (this.kanban) this.columns($("members"),this.agents);
    else {
      $("members").className = "grid";
      $("members").replaceChildren(...this.agents.map(item => this.card(item)));
      if (!this.agents.length) $("members").append(el("p",t("Пока нет агентов","No agents yet"),"muted"));
    }
  }

  columns(node, items) {
    node.className = "columns";
    node.replaceChildren();
    for (const state of states.keys()) {
      const rows = items.filter(item => item.state === state);
      if (state === "stopped" && !rows.length) continue;
      const column = el("section");
      column.append(badge({state}),el("small",rows.length),...rows.map(item => this.card(item)));
      node.append(column);
    }
  }

  card(item) {
    const card = el("button",null,"card");
    card.append(badge(item));
    if (this.native && item.callsign && item.role && item.role !== "Агент") {
      card.append(el("strong",item.role),el("span",item.title,"agent-status"));
    } else card.append(el("strong",item.title));
    const c = this.channels.find(c => c.run === item.run);
    card.append(el("small",[item.callsign || item.owner || item.agent, c?.project.title,channelTitle(c)].filter(Boolean).join(" / ")));
    card.onclick = () => this.details(item);
    return card;
  }

  inbox(questions,pending) {
    renderInbox(this,questions,pending);
  }

  question(item) {
    openQuestion(this,item);
  }

  modal(title, save, label=() => t("Сохранить","Save")) {
    const $ = this.$;
    this.catalog?.close();
    this.executions?.close();
    bind($("caption"),typeof title === "function" ? title : () => title);
    bind($("error"),() => "");
    $("fields").replaceChildren();
    bind($("save"),typeof label === "function" ? label : () => label);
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
        if ($("editor").onsubmit === submit) bind($("error"),() => boardMessage(err));
      } finally {
        if ($("editor").onsubmit === submit) $("save").disabled = $("close").disabled = false;
      }
    };
    $("editor").onsubmit = submit;
    $("sheet").showModal();
    return $("fields");
  }

  field(label, type, maxLength) {
    const group = el("label"), input = el(type);
    if (maxLength) input.maxLength = maxLength;
    group.append(el("span",label),input);
    this.$("fields").append(group);
    return input;
  }

  newLocal(initial="basic") {
    const fields = this.modal(() => t("Новый агент","New agent"), async () => {
      const body = {name:id.value,run:run.value,title:title.value.trim() || id.value,template:template.value};
      const created = await this.feed.request("/local-agents",body,AbortSignal.timeout(10000));
      this.controls.refresh();
      return created.run;
    },() => t("Создать агента","Create agent"));
    const template = this.field(() => t("Шаблон","Template"),"select");
    options(template,[["basic",() => t("Свой Python-агент","Custom Python")],["telegram",() => t("Каналы Telegram","Telegram channels")]],initial);
    const id = this.field(() => t("ID агента","Agent ID"),"input",80);
    const title = this.field(() => t("Название","Display name"),"input",80);
    const run = this.field(() => t("Канал проекта (RUN)","Project channel (RUN)"),"input",80);
    run.value = this.run || "demo";
    for (const input of [id,run]) {
      input.required = true;
      input.pattern = "[A-Za-z0-9_][A-Za-z0-9_.\\-]{0,79}";
      label(input,"Используйте латинские буквы, цифры и подчёркивания. Точки и дефисы допустимы после первого символа.",
        "Use letters A–Z, digits or underscores. Dots and hyphens are allowed after the first character.","title");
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
      if (telegram) label(help,
        "Первый запуск проверит примеры постов. Для работы с каналами настройте channels.json и сохраните токен отдельного бота в bot.token.",
        "The first run checks sample posts. For live channels, configure channels.json and save a dedicated bot token in bot.token.");
      else label(help,
        "Пример выводит приветствие. Добавьте свою проверку в check(). Для одной проверки нажмите «Запустить».",
        "The sample prints a greeting. Edit check() to add your own logic. Select Run for one check.");
    };
    template.onchange = id.oninput = refresh;
    refresh();
    id.focus();
  }

  delegate(item) {
    let title, provider;
    const fields = this.modal(() => item ? t("Продолжить работу","Continue work") : t("Новое поручение","New assignment"), async () => {
      const text = body.value.trim();
      if (!text || (!item && !title.value.trim())) throw new BoardError("Заполните поля поручения.","Complete the assignment details.");
      const path = item ? "/controls/"+encodeURIComponent(item.id)+"/message" : "/delegations";
      const data = item ? {message:text} : {title:title.value.trim(),provider:provider.value,task:text};
      const created = await this.feed.request(path,data,AbortSignal.timeout(15000));
      this.controls.refresh();
      return created.run;
    },() => item ? t("Отправить","Send") : t("Запустить","Start"));
    if (item) fields.append(el("strong",item.name));
    else {
      title = this.field(() => t("Название работы","Assignment title"),"input",80);
      title.required = true;
      provider = this.field(() => t("Исполнитель","Assignee"),"select");
      for (const id of this.delegation.providers) provider.append(new Option(id==="codex"?"Codex":"Hermes",id));
    }
    const body = this.field(() => item ? t("Сообщение агенту","Message to agent") : t("Задание","Task"),"textarea",4000);
    body.required = true;
    fields.append(el("small",() => t("Отчёт будет доступен в канале ","The report will appear in channel ") +
      (item?.run || this.delegation.run)+"."));
    (title || body).focus();
  }

  create(kind, project, initialRun = this.run) {
    const task = kind === "tasks";
    const names = {
      projects:() => t("Новый проект","New project"),
      channels:() => t("Новый канал","New channel"),
      tasks:() => t("Новая задача","New task")
    };
    const projectId = project?.id || this.project?.id;
    let run, body, agent;
    this.modal(names[kind], async () => {
      const data = {title:title.value.trim()};
      if (!data.title) throw new BoardError("Укажите название.","Enter a title.");
      if (kind === "channels") data.project = projectId;
      if (task) Object.assign(data,{run:run.value,body:body.value.trim() || null,agent:agent.value || null});
      const created = await this.feed.request("/" + kind,data,AbortSignal.timeout(9000));
      return task ? null : (created.run || created.id);
    },() => t("Создать","Create"));
    const title = this.field(() => t("Название","Title"),"input",task ? 140 : 80);
    title.required = true;
    title.focus();
    if (task) {
      run = this.field(() => t("Проект и канал","Project and channel"),"select");
      options(run,this.channelOptions(),initialRun);
      agent = this.field(() => t("Исполнитель","Assignee"),"select");
      run.onchange = () => options(agent,[["",() => t("Без исполнителя","Unassigned")],...this.people(run.value)]);
      run.onchange();
      body = this.field(() => t("Описание","Description"),"textarea",1600);
    }
  }

  writeTo(item) {
    this.recipient = item.agent;
    this.$("sheet").close();
    this.navigate("messages",item.run);
  }

  details(item) {
    if (item.execution) return this.executions.show(item);
    if (item.question_key) return this.question(item);
    const edit = this.native && !item.callsign;
    let state;
    const fields = this.modal(() => item.callsign || t("Задача","Task"),edit ? async () => {
      if (state.value !== item.state) {
        const {id,run,revision} = item;
        const target = state.value;
        await this.feed.request("/tasks/move",{id,run,revision,state:target},AbortSignal.timeout(9000));
      }
    } : null);
    fields.append(el("strong",item.title));
    if (item.body || item.note) fields.append(el("p",item.body || item.note));
    if (!item.callsign && item.result?.trim()) {
      fields.append(el("strong",() => t("Ответ агента","Agent response")),el("p",item.result));
    }
    if (edit) {
      state = this.field(() => t("Статус","Status"),"select");
      options(state,[...states],item.state);
    } else fields.append(badge(item));
    const c = this.channels.find(c => c.run === item.run);
    fields.append(el("small",() => [roleLabel(item.role) || item.agent, date.format(item.ts)].filter(Boolean).join(" · ")));
    if (edit && this.data.supports_traces) {
      for (const job of this.data.activity) {
        if (job.run !== item.run || job.task_id !== item.id) continue;
        const trace = el("button",() => t("Вызовы · ","Calls · ") + job.agent + " · " + date.format(job.started_ms),"trace-link");
        trace.type = "button";
        trace.onclick = () => this.executions.trace(job);
        fields.append(trace);
      }
    }
    if (c) fields.append(link(() => channelPath(c),"board",item.run));
    if (item.callsign && this.controls) {
      const controls = el("div");
      fields.append(controls);
      this.controls.details(controls,item);
    }
    if (item.callsign && item.agent && this.collaboration) {
      const reports = el("button",() => t("Отчёты агента","Agent reports"));
      reports.type = "button";
      reports.onclick = () => {
        reports.remove();
        showArchive(fields,this.feed,this.agents,badge,item.run,item.agent);
      };
      fields.append(reports);
    }
    if (item.callsign && this.editable) {
      const message = el("button",() => t("Написать агенту","Message agent"));
      message.type = "button";
      message.onclick = () => this.writeTo(item);
      fields.append(message);
    }
  }

  search() {
    const fields = this.modal(() => t("Поиск","Search"));
    const input = this.field(() => t("Проекты, каналы, агенты и задачи","Projects, channels, agents and tasks"),"input",120);
    const results = el("div",null,"hits");
    fields.append(results);
    const items = this.channels.map(c => [() => channelPath(c),"board",c.run]);
    for (const a of this.roster || []) items.push([a.callsign + " · " + a.title,a.execution ? "board" : "agents",a.run]);
    for (const task of this.data.tasks) items.push([task.title,task.question_key ? "questions" : "tasks",task.run]);
    input.oninput = () => {
      const query = input.value.trim().toLowerCase();
      const hits = items.filter(([title]) => (typeof title === "function" ? title() : title).toLowerCase().includes(query)).slice(0,40);
      results.replaceChildren(...hits.map(([title,tab,run]) => link(title,tab,run)));
      if (!hits.length) results.append(el("p",() => t("Ничего не найдено","No results"),"muted"));
    };
    results.onclick = () => this.$("sheet").close();
    input.oninput();
    input.focus();
  }

  channelOptions() {
    return this.channels.map(c => [c.run,() => channelPath(c)]);
  }

  people(run) {
    return this.data.cards.filter(a => a.run === run && a.agent).map(a => [a.agent,a.callsign]);
  }

  async messages() {
    const $ = this.$, log = $("posts");
    options($("channel"),this.channelOptions(),this.run);
    options($("recipient"),[["",() => t("Всем","Everyone")],...this.people(this.run)],this.recipient ?? $("recipient").value);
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
        const name = () => (post.author === "Вы" ? t("Вы","You") : post.author) + (post.agent ? " → " + post.agent : "");
        block.append(el("b",name),el("time",() => date.format(post.ts)),el("p",post.text));
        log.append(block);
      }
      if (!posts.length) log.append(el("p",() => t("В этом канале пока нет сообщений.","No messages in this channel yet."),"muted"));
      if (bottom) log.scrollTop = log.scrollHeight;
    } catch {
      if (!signal.aborted) label($("postStatus"),"Не удалось загрузить обсуждение.","Could not load the discussion.");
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
      if (this.run === run) label($("postStatus"),"","");
      if (!this.host.hidden && !document.hidden) this.feed.start();
    } catch {
      if (this.run === run) label($("postStatus"),"Отправка не подтверждена. Проверьте обсуждение перед повтором.",
        "Could not confirm delivery. Check the discussion before trying again.");
    } finally {
      button.disabled = false;
    }
  }
}
