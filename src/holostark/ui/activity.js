import {locale, t} from "./i18n.js";
// The default board is a projection of the live snapshot. Event bodies stay in the drill-down.
import {badge, channelTitle, date, el, link, number} from "./board-view.js";

const id = (run, name) => run + ":" + name;
const rowKey = item => id(item.run,item.execution || "service:" + item.callsign);
const live = item => !["done","stopped"].includes(item.state);
const activeChannel = c => c.pending.length || c.openTasks || c.awaiting || c.agents.some(live);
const subsets = {cached_input_tokens:"input_tokens",reasoning_output_tokens:"output_tokens"};

export function tokens(usage) {
  return usage && usage.measured !== 0 ? number.format(usage.input_tokens + usage.output_tokens) : "—";
}

export function totals(values) {
  const sums = {executions:0, measured:0, input_tokens:0, output_tokens:0,
    cached_input_tokens:0, reasoning_output_tokens:0};
  for (const value of values) {
    sums.executions += value.executions;
    sums.measured += value.measured;
    sums.input_tokens += value.input_tokens;
    sums.output_tokens += value.output_tokens;
    for (const key in subsets) {
      // A zero-token RSS job cannot hide the known cache usage of model jobs.
      if (value[subsets[key]] > 0 && value[key] == null) delete sums[key];
      else if (key in sums) sums[key] += value[key] ?? 0;
    }
  }
  return sums;
}

// An agent may publish both a long-lived service card and individual concurrent jobs.
export function roster({cards, activity = []}) {
  if (!activity.length) return cards;
  const services = new Map(cards.map(card => [id(card.run,card.agent), card]));
  const covered = new Set();
  const jobs = activity.map(job => {
    const key = id(job.run,job.agent);
    covered.add(key);
    const card = services.get(key);
    return {...job, callsign:card?.callsign || job.agent, role:job.role || card?.role, card};
  });
  return jobs.concat(cards.filter(card => !covered.has(id(card.run,card.agent))));
}

// Execution ids are unique within their channel. Preserve the parent chain when filtering.
export function forest(agents, activeOnly = false) {
  const nodes = agents.map(item => ({item, children:[]}));
  const index = new Map();
  for (const node of nodes) {
    if (node.item.execution) index.set(id(node.item.run,node.item.execution),node);
  }
  const roots = [];
  for (const node of nodes) {
    const {parent,run} = node.item;
    const owner = parent && index.get(id(run,parent));
    if (owner && owner !== node) owner.children.push(node);
    else roots.push(node);
  }
  const result = [];
  const seen = new Set();
  function visit(node, depth) {
    if (seen.has(node)) return;
    seen.add(node);
    const entry = {item:node.item, depth, count:0};
    result.push(entry);
    for (const child of node.children) {
      const length = result.length;
      visit(child, depth + 1);
      if (result.length > length) entry.count++;
    }
    if (activeOnly && !live(node.item) && !entry.count) result.pop();
  }
  for (const node of roots) visit(node,0);
  for (const node of nodes) visit(node,0);
  return result;
}

// Keep all channels of the same project together. A filter may hide idle rows,
// but never hides an unanswered question or narrows the recorded token totals.
export function projectGroups(data, agents, run, favorites) {
  const groups = [], channels = new Map();
  for (const project of data.projects) {
    const group = {project, channels:[], usage:[], pending:0, active:false};
    for (const chat of project.chats) {
      if (run && chat.run !== run) continue;
      const channel = {...chat, agents:[], pending:[], awaiting:0, questions:0, openTasks:0, tasks:0, hasUsage:false};
      group.channels.push(channel);
      channels.set(chat.run,{group,channel});
    }
    if (group.channels.length) groups.push(group);
  }
  for (const agent of agents) {
    const target = channels.get(agent.run);
    if (!target) continue;
    target.channel.agents.push(agent);
    target.group.active ||= live(agent);
  }
  // Token samples change ts constantly. Keep the row under the pointer.
  const byName = new Intl.Collator(locale(),{numeric:true}).compare;
  for (const {channel} of channels.values()) {
    channel.agents.sort((a,b) => byName(a.agent,b.agent) ||
      (b.started_ms ?? 0) - (a.started_ms ?? 0) || byName(a.execution,b.execution));
  }
  for (const info of data.usage || []) {
    const target = channels.get(info.run);
    if (!target) continue;
    target.channel.hasUsage = true;
    target.group.usage.push(info);
  }
  for (const task of data.tasks) {
    const target = channels.get(task.run);
    if (!target) continue;
    if (!task.question_key) {
      target.channel.tasks++;
      if (live(task)) {
        target.channel.openTasks++;
        target.group.active = true;
      }
      continue;
    }
    target.channel.questions++;
    if (task.state === "blocked") {
      target.group.pending++;
      target.channel.pending.push(task);
    } else if (task.state === "working" && task.answer) {
      target.channel.awaiting++;
      target.group.active = true;
    }
  }
  // An empty default channel should not push the first active channel off screen.
  // Leave navigation and the directly selected channel intact.
  for (const group of groups) {
    if (group.channels.length < 2) continue;
    const populated = group.channels.filter(c => c.agents.length || c.tasks || c.questions || c.hasUsage);
    if (populated.length) group.channels = populated;
  }
  return groups.sort((a,b) => b.pending - a.pending ||
    Number(favorites.has(b.project.id)) - Number(favorites.has(a.project.id)) ||
    Number(b.active) - Number(a.active));
}

function setDate(time,ts) {
  const when = new Date(ts);
  const sameDay = when.toDateString() === new Date().toDateString();
  const text = sameDay ? when.toLocaleTimeString(locale(),{hour:"2-digit",minute:"2-digit",hourCycle:"h23"}) : date.format(ts);
  time.textContent = text;
  time.dateTime = when.toISOString();
  time.title = when.toLocaleString(locale());
}

function tokenButton(project, usage, board, meters) {
  const button = el("button",null,"token-value");
  const number = el("b");
  button.append(el("span",t("Токены","Tokens")),number);
  button.title = t("Открыть расход по агентам за всё время","View all-time usage by agent");
  const update = rows => {
    number.textContent = tokens(totals(rows));
    button.onclick = () => board.executions.costs(rows,project.title);
  };
  update(usage);
  meters.set(project.id,update);
  return button;
}

function agentRow({item, depth, count}, open, readings) {
  const row = el("button",null,"activity-row");
  row.dataset.key = rowKey(item);
  const name = el("span",null,"identity");
  name.style.setProperty("--level",Math.min(depth,5));
  if (depth || item.parent) {
    const elbow = el("span","↳","branch");
    elbow.title = depth ? t("Дочерний агент","Child agent") : t("Родитель в истории запусков","Parent is in the run history");
    name.append(elbow);
  }
  const label = el("span",null,"identity-label");
  label.append(el("b",item.callsign));
  if (count) label.append(el("small","↳ " + count,"children"));
  if (item.role && item.role !== "Агент") label.append(el("small",item.role,"role"));
  name.append(label);
  const task = el("span",null,"assignment");
  task.append(el("span",item.title));
  if (live(item) && item.preview && item.preview !== item.title) task.append(el("small",item.preview));
  const usage = el("span",null,"token-number");
  usage.dataset.prefix = t("Токены за запуск · ","Run tokens · ");
  const time = el("time");
  row.append(name,task,badge(item),usage,time);
  const update = current => {
    usage.textContent = tokens(current.usage);
    usage.title = current.usage
      ? t("Вход ","Input ") + number.format(current.usage.input_tokens) +
        t(" · выход "," · output ") + number.format(current.usage.output_tokens)
      : t("Агент не передал данные о токенах","No token usage reported");
    setDate(time,current.ts);
    row.onclick = () => open(current);
  };
  readings.set(row.dataset.key,update);
  update(item);
  return row;
}

export function sameRoster(previous, agents) {
  return previous?.size === agents.length && agents.every(item => {
    const old = previous.get(rowKey(item));
    return old && old.state === item.state && old.preview === item.preview && old.role === item.role;
  });
}

export class ActivityBoard {
  activeOnly = false;

  constructor(board) {
    this.board = board;
    const $ = board.$;
    $("filterAll").onclick = () => this.filter(false);
    $("filterLive").onclick = () => this.filter(true);
    $("allUsage").onclick = () => board.executions.costs(this.scope,board.project?.title);
  }

  filter(activeOnly) {
    this.activeOnly = activeOnly;
    this.render();
  }

  render(activityOnly = false) {
    const board = this.board, $ = board.$;
    const groups = projectGroups(board.data,board.agents,board.run,board.favorites);
    this.scope = groups.flatMap(group => group.usage);
    const report = totals(this.scope);
    $("allTokens").textContent = tokens(report);
    $("allUsage").hidden = !report.executions;
    const previous = this.snapshot;
    this.snapshot = new Map(board.agents.map(item => [rowKey(item),item]));
    if (activityOnly && sameRoster(previous,board.agents)) {
      for (const [key,item] of this.snapshot) {
        if (previous.get(key).seq !== item.seq) this.readings.get(key)?.(item);
      }
      for (const {project,usage} of groups) this.meters.get(project.id)?.(usage);
      return;
    }
    this.readings = new Map();
    this.meters = new Map();
    $("filterAll").textContent = t("Все · ","All · ") + board.agents.length;
    $("filterLive").textContent = t("Активные · ","Active · ") + board.agents.filter(live).length;
    $("filterAll").setAttribute("aria-pressed",String(!this.activeOnly));
    $("filterLive").setAttribute("aria-pressed",String(this.activeOnly));
    const host = $("projectActivity"), focusKey = board.root.activeElement?.dataset.key;
    host.replaceChildren();
    for (const group of groups) {
      if (this.activeOnly && !group.active && !group.pending) continue;
      this.group(host,group);
    }
    if (!host.childElementCount) {
      host.append(el("p",this.activeOnly ? t("Активных агентов сейчас нет.","No agents are currently active.") :
        t("Создайте первый проект, чтобы собрать его задачи и агентов в одном месте.",
          "Create your first project to keep its agents and tasks in one place."),"muted"));
    }
    if (focusKey) {
      const focused = [...host.querySelectorAll("[data-key]")].find(node => node.dataset.key === focusKey);
      focused?.focus({preventScroll:true});
    }
  }

  group(host,{project,channels,usage}) {
    if (this.activeOnly) channels = channels.filter(activeChannel);
    const board = this.board, main = channels[0];
    const section = el("section",null,"activity-group");
    const head = el("div",null,"group-head");
    const title = el("h2");
    const label = board.run ? channelTitle(main,project) : project.title;
    const name = link(label,"board",main.run);
    const initial = el("b",project.title[0].toUpperCase(),"project-initial");
    initial.dataset.color = project.id.charCodeAt(0) % 6;
    name.prepend(initial);
    title.append(name);
    head.append(title);
    if (usage.length && !board.run) {
      head.append(tokenButton(project,usage,board,this.meters));
    }
    const showNames = !board.run && project.chats.length > 1;
    if (board.editable && !board.run && !showNames) head.append(link(t("Обсуждение ↗","Discussion ↗"),"messages",main.run));
    section.append(head);
    for (const channel of channels) this.channel(section,channel,showNames,project);
    host.append(section);
  }

  channel(section,channel,showName,project) {
    const {run,agents,pending,awaiting} = channel;
    const board = this.board;
    const rows = forest(agents,this.activeOnly);
    if (showName) {
      const row = el("div",null,"channel-head");
      row.append(link("# " + channelTitle(channel,project),"board",run));
      if (board.editable) row.append(link(t("Обсуждение ↗","Discussion ↗"),"messages",run));
      section.append(row);
    }
    if (pending.length) {
      const first = pending[0];
      const question = el("button",null,"pending-line");
      question.dataset.key = first.id;
      question.append(el("span",first.agent + t(" ждёт ответа"," needs your input")),el("b",first.title),
        el("span",pending.length > 1 ? t("Все вопросы · ","All questions · ") + pending.length : t("Ответить →","Reply →")));
      question.onclick = () => pending.length > 1 ? board.navigate("questions",run) : board.question(first);
      section.append(question);
    }
    if (awaiting) {
      const receipt = link(t("Сохранённые ответы без подтверждения · ","Replies awaiting confirmation · ") +
        awaiting + " →","questions",run);
      receipt.className = "awaiting-line";
      section.append(receipt);
    }
    if (rows.length) {
      const labels = el("div",null,"activity-labels");
      const columns = t(["Агент","Задача","Статус","Токены за запуск","Обновлено"],
        ["Agent","Task","Status","Run tokens","Updated"]);
      for (const label of columns) labels.append(el("span",label));
      const traces = board.data.supports_traces && rows.some(row => row.item.execution);
      labels.classList.toggle("with-traces",Boolean(traces));
      section.append(labels,...rows.map(row => {
        const entry = agentRow(row,item => board.details(item),this.readings);
        if (!traces) return entry;
        const line = el("div",null,"activity-line");
        line.append(entry);
        if (row.item.execution) {
          const action = el("button",t("Вызовы","Calls"),"trace-link");
          action.dataset.key = "trace:" + rowKey(row.item);
          action.setAttribute("aria-label",t("Вызовы · ","Calls · ") + row.item.agent);
          action.onclick = () => board.executions.trace(row.item);
          line.append(action);
        }
        return line;
      }));
    } else this.emptyChannel(section,channel,project);
  }

  emptyChannel(section,channel,project) {
    const {run,openTasks,tasks,questions,pending,awaiting,hasUsage} = channel;
    const jump = (label,tab) => {
      const row = link(label + " →",tab,run);
      row.className = "awaiting-line";
      section.append(row);
    };
    if (openTasks) jump(t("Открытые задачи · ","Open tasks · ") + openTasks,"tasks");
    else if (tasks && !this.activeOnly) jump(t("Все задачи · ","All tasks · ") + tasks,"tasks");
    if (pending.length || awaiting) return;
    if (questions) jump(t("Вопросы · ","Questions · ") + questions,"questions");
    if (tasks || questions) return;
    if (hasUsage) {
      const costs = el("button",t("Расход токенов →","View token usage →"),"awaiting-line");
      costs.onclick = () => this.board.executions.costs(this.scope.filter(row => row.run === run),project.title);
      section.append(costs);
    } else {
      const action = el("button",t("＋ Добавить задачу","＋ Add a task"),"awaiting-line");
      action.onclick = () => this.board.create("tasks",project,run);
      section.append(action);
    }
  }
}
