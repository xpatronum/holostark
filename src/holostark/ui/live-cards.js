import {locale, t} from "./i18n.js";
import {date, el, link, roleLabel, states} from "./board-view.js";
import {tokens} from "./activity.js";
import {channelDestination} from "./board-tasks.js";
import {jobKey, openJob, quietFor, quotaInfo, remaining, roadmapInfo, suggestions} from "./live-model.js";
import {bot} from "./live-bots.js";

export function button(text, onClick, cls) {
  const part = el("button",text,cls);
  part.type = "button";
  part.onclick = onClick;
  return part;
}

export function icon(name, title, action, cls) {
  const part = button(null,action,cls);
  part.title = title;
  part.setAttribute("aria-label",title);
  const svg = document.createElementNS("http://www.w3.org/2000/svg","svg");
  const use = document.createElementNS(svg.namespaceURI,"use");
  svg.setAttribute("class","icon");
  svg.setAttribute("aria-hidden","true");
  use.setAttribute("href","#" + name);
  svg.append(use);
  part.append(svg);
  return part;
}

function heading(title, note = "") {
  const head = el("div",null,"ls-heading");
  head.append(el("h3",title));
  if (note) head.append(el("small",note));
  return head;
}

function clock(ms) {
  if (ms < 1000) return t("< 1 с","< 1 s");
  const seconds = Math.floor(ms / 1000), minutes = Math.floor(seconds / 60);
  const pad = n => String(n).padStart(2,"0");
  return (minutes < 60 ? minutes : Math.floor(minutes / 60) + ":" + pad(minutes % 60)) + ":" + pad(seconds % 60);
}

function span(ms) {
  const minutes = Math.max(1,Math.ceil(ms / 60000)), hours = Math.floor(minutes / 60);
  const part = (n,unit) => n ? n + " " + unit : "";
  const mins = part(minutes % 60,t("мин","min")), hrs = part(hours % 24,t("ч","h"));
  if (hours >= 24) return [part(Math.floor(hours / 24),t("д","d")),hrs].join(" ").trim();
  return [hrs,mins].join(" ").trim();
}

function bar(percent) {
  const track = el("div",null,"ls-track");
  const fill = el("span");
  fill.style.width = percent + "%";
  track.append(fill);
  track.setAttribute("aria-hidden","true");
  return track;
}

function segments(states) {
  const row = el("div",null,"ls-segments");
  row.setAttribute("aria-hidden","true");
  for (const state of states.slice(0,40)) row.append(el("span",null,"ls-" + state));
  return row;
}

export function limitsCard(live, card) {
  const {limits} = live.extra || {};
  const head = heading(t("Лимиты Codex","Codex limits"));
  card.append(head);
  const {stale,windows,first,lasts} = quotaInfo(limits,Date.now());
  if (!windows.length) {
    card.append(el("p",live.failed ? t("Не удалось обновить лимиты.","Could not refresh limits.") :
      live.extra ? t("В подключённых сессиях пока нет данных о лимитах.","No limits in connected sessions yet.") :
      t("Загрузка…","Loading…")));
    return;
  }
  const source = el("small",limits.source === "windows" ? "Windows" : limits.source === "wsl" ? "WSL" : t("Локально","Local"),"ls-source");
  source.title = t("Последний замер для аккаунта","Latest account reading");
  source.classList.toggle("ls-fresh",!stale && !live.failed);
  head.append(source);
  const name = window => window.minutes === 300 ? t("5 часов","5 hours") : t("Неделя","Week");
  for (const window of windows) {
    const row = el("div",null,"ls-limit");
    const line = el("div",null,"ls-line");
    line.append(el("b",name(window)),el("small",window.expired ? t("Окно завершилось","Window ended") :
      t("сброс через ","resets in ") + span(window.left)),el("strong",window.expired ? "—" : window.percent + "%"));
    row.dataset.level = window.percent >= 85 ? "high" : window.percent >= 65 ? "mid" : "low";
    row.title = t("Сброс · ","Reset · ") + date.format(window.resets_ms);
    row.append(line,bar(window.expired ? 0 : window.used_percent));
    card.append(row);
  }
  if (first && !live.failed) {
    card.append(el("p",name(first) + (first.percent === 100 ? t(" · лимит исчерпан"," · limit reached") :
      t(" · при таком темпе осталось ≈ "," · at this pace ≈ ") + span(first.full)),"ls-caution"));
  } else if (lasts && !live.failed) {
    card.append(el("p",t("При таком темпе хватит до сброса","On track to last until reset"),"ls-positive"));
  }
  const stamp = date.format(limits.observed_ms);
  const note = live.failed ? t("Нет связи · ","Offline · ") : stale ? t("Последний замер · ","Last reading · ") :
    t("Замер · ","Measured · ");
  card.append(el("small",note + stamp,"ls-stamp"));
}

export function askCard(live, card) {
  const {board,model} = live, {pending,awaiting} = model;
  const roadmap = live.roadmap;
  const index = roadmap?.incomplete ? -1 : roadmap?.phases.findIndex(x => x.state === "review");
  const phase = roadmap?.phases[index];
  if (!(pending.length || awaiting.length || phase)) return;
  const prompt = (title,details,action,click,key,destination) => {
    const row = el("div",null,"ls-request"), copy = el("div");
    copy.append(el("b",title));
    if (destination) copy.append(el("small",destination));
    copy.append(el("span",details));
    const control = button(action,click,"ls-gold");
    control.dataset.focus = key;
    if (destination) control.ariaDescription = destination;
    row.append(copy,control);
    row.title = details;
    card.append(row);
  };
  if (pending.length) {
    const first = pending[0];
    prompt(first.agent + t(" ждёт ответа"," needs you"),first.title,t("Ответить","Reply"),
      () => board.question(first),"question/" + first.run + "/" + first.id,channelDestination(board,first.run) ?? first.run);
  }
  if (pending.length > 1 || awaiting.length) {
    const details = [pending.length > 1 && t("Все вопросы · ","All questions · ") + pending.length,
      awaiting.length && t("Ждут подтверждения · ","Awaiting confirmation · ") + awaiting.length].filter(Boolean).join("   /   ");
    const inbox = link(details + " →","questions",board.run);
    inbox.dataset.focus = "questions";
    card.append(inbox);
  }
  if (phase) prompt(t("Этап на проверке","Phase for review"),phase.name,t("Проверить","Review"),
    () => live.review(index),"ask/" + phase.name);
}

function toggle(live, key, label, openLabel) {
  const isOpen = live.expanded.has(key);
  const control = button(isOpen ? openLabel : label,() => {
    if (!live.expanded.delete(key)) live.expanded.add(key);
    live.draw();
  },"ls-disclosure");
  control.dataset.focus = key;
  control.setAttribute("aria-expanded",String(isOpen));
  return control;
}

function jobRow(live, job, depth = 0) {
  const key = jobKey(job);
  const row = button(null,() => live.board.details(live.jobs.get(key) || job),"ls-job");
  row.dataset.focus = "job/" + key;
  row.dataset.state = job.state;
  if (depth || job.parent) row.classList.add("ls-child");
  const image = el("div",null,"ls-avatar");
  bot(job,image,row);
  const info = el("div",null,"ls-job-info");
  const top = el("div",null,"ls-line");
  const name = el("b",job.callsign || job.agent);
  const time = el("time");
  top.append(name,time);
  const active = openJob(job), progress = active && job.progress;
  const preview = progress && /^(?:STATUS|СТАТУС)\s*:/iu.test(job.preview) ? "" : job.preview;
  const title = active && (progress?.doing || preview) || job.title;
  const doing = el("span",title,"ls-doing");
  const line = el("div",null,"ls-line ls-meta");
  const state = el("small"), usage = el("small");
  const channel = live.board.channels.find(c => c.run === job.run);
  row.title = [channel?.project.title,roleLabel(job.role),job.title,job.preview,date.format(job.ts)].filter(Boolean).join(" · ");
  const update = now => {
    const item = live.jobs.get(key) || job;
    const running = active && live.online;
    const ms = (running ? now : item.ts) - item.started_ms;
    time.textContent = ms >= 0 ? clock(ms) : "—";
    const quiet = running && quietFor(item,now);
    const eta = running && !quiet ? remaining(item,now) : null;
    const estimate = eta && (eta.ms < 60000 ? Math.ceil(eta.ms / 1000) + t(" с"," s") : span(eta.ms));
    const status = !running && active ? t("Нет связи","Offline") : eta ?
      t("ещё ≈ ","≈ ") + estimate + t(""," left") : states.get(item.state)?.() || item.state;
    state.textContent = (progress ? progress.percent + "% · " : "") + status;
    state.title = eta?.source === "history" ? t("Медиана запусков · ","Median of runs · ") + item.sample_count :
      eta ? t("Оценка по отчёту агента","Estimated from agent progress") : "";
    const spent = item.usage ? tokens(item.usage) + t(" ток."," tok.") : item.model || roleLabel(item.role) || "";
    usage.textContent = item.last_tool?.name || spent;
    usage.title = item.last_tool ? t("Последний инструмент · ","Last tool · ") + item.last_tool.name +
      " · " + date.format(item.last_tool.ts) + " · " + spent : spent;
    row.classList.toggle("ls-quiet",!!quiet);
    if (quiet) {
      usage.textContent = t("Нет событий ","No events for ") + clock(quiet);
      usage.title = t("Последнее обновление · ","Last update · ") + date.format(item.ts) + " · " + usage.title;
    }
  };
  update(Date.now());
  if (active) live.clocks.push(update);
  line.append(state,usage);
  info.append(top,doing,line);
  if (progress || job.state === "done") info.append(bar(progress ? progress.percent : 100));
  row.append(image,info);
  return row;
}

export function agentsCard(live, card) {
  const {active,history,working,blocked,queued,services,queue} = live.model;
  const summary = [working + t(" в работе"," working"),blocked && blocked + t(" ждут"," blocked"),
    queued && queued + t(" в очереди"," queued")].filter(Boolean).join(" · ");
  const head = heading(t("Агенты","Agents"),summary);
  const bell = icon(live.prefs.sound ? "bell" : "mute",live.prefs.sound ?
    t("Выключить звук","Mute alerts") : t("Звук при завершении и новых вопросах","Sound on completion and new questions"),
    () => live.toggleSound(),"ls-bell");
  bell.setAttribute("aria-pressed",String(!!live.prefs.sound));
  bell.dataset.focus = "bell";
  head.append(bell);
  card.append(head);
  if (live.soundError) card.append(el("small",t("Браузер заблокировал звук","Audio blocked by the browser")));
  const past = history.filter(job => job.state === "done");
  const stages = [...past,...active.map(row => row.item),...queue];
  if (stages.length > 1 && stages.length <= 40) {
    const chart = segments(stages.map(job => job.state));
    chart.title = t("Последние запуски и открытые задачи","Latest runs and open tasks");
    card.append(chart);
  }
  const timeline = el("div",null,"ls-timeline");
  const visible = active.length ? 0 : 3;
  const recent = history.slice(0,visible);
  for (const row of active) timeline.append(jobRow(live,row.item,row.depth));
  if (history.length) {
    const label = t("Последние запуски","Recent runs") + " · " + history.length;
    if (history.length > visible) {
      timeline.append(toggle(live,"recent",label + "  ›",t("Свернуть историю","Collapse recent runs") + "  ‹"));
    } else timeline.append(el("small",label,"ls-caption"));
    const rows = live.expanded.has("recent") ? history : recent;
    for (const job of rows) timeline.append(jobRow(live,job));
  }
  for (const service of services) {
    const row = button(null,() => live.board.details(service),"ls-task");
    row.dataset.focus = "service/" + service.run + "/" + service.agent;
    row.append(el("b",service.callsign),el("small",t("Служба","Service")));
    timeline.append(row);
  }
  if (!active.length && !history.length && !services.length) {
    timeline.append(el("p",t("Здесь появятся запуски агентов.","Agent runs will appear here.")));
  }
  if (queue.length) {
    timeline.append(el("small",t("Задачи доски · ","Board tasks · ") + queue.length,"ls-caption"));
    for (const item of queue.slice(0,4)) {
      const row = button(null,() => live.board.details(item),"ls-task");
      row.dataset.focus = "task/" + item.run + "/" + item.id;
      row.dataset.state = item.state;
      row.append(el("span",item.title),el("small",states.get(item.state)?.()));
      timeline.append(row);
    }
    if (queue.length > 4) {
      const all = link(t("Все задачи →","All tasks →"),"tasks",live.board.run);
      all.dataset.focus = "tasks";
      timeline.append(all);
    }
  }
  card.append(timeline);
}

export function ideasCard(live, card) {
  const byRun = suggestions(live.model.history,live.prefs.discarded);
  if (!byRun.size) return;
  card.append(heading(t("Предложения агентов","Agent suggestions")));
  for (const [run,ideas] of byRun) {
    const destination = channelDestination(live.board,run);
    if (!destination) continue;
    const group = el("div",null,"ls-ideas");
    const selected = () => ideas.filter(idea => live.selected.has(idea.key));
    const draft = button(t("В черновик","Add to draft"),() =>
      live.draft(run,selected().map(idea => idea.text).join("\n")),"ls-action");
    const discard = button(t("Скрыть","Dismiss"),() => {
      const ids = selected().map(idea => idea.key);
      live.save({discarded:[...live.prefs.discarded,...ids].slice(-150)});
      for (const id of ids) live.selected.delete(id);
      live.draw();
    },"ls-subtle");
    draft.dataset.focus = "draft/" + run;
    discard.dataset.focus = "discard/" + run;
    const sync = () => { draft.disabled = discard.disabled = !selected().length; };
    for (const idea of ideas) {
      const label = el("label"), box = el("input"), text = el("span",idea.text);
      box.type = "checkbox";
      box.dataset.focus = idea.key;
      box.checked = live.selected.has(idea.key);
      box.onchange = () => {
        if (box.checked) live.selected.add(idea.key);
        else live.selected.delete(idea.key);
        sync();
      };
      text.append(el("small",idea.agent + " · " + destination));
      label.append(box,text);
      group.append(label);
    }
    sync();
    const actions = el("div",null,"ls-line");
    actions.append(draft,discard);
    group.append(actions);
    card.append(group);
  }
}

function hours(values) {
  const digits = values.map(value => value.toLocaleString(locale(),{maximumFractionDigits:1}));
  return [...new Set(digits)].join("–") + t(" ч"," h");
}

export function roadmapCard(live, card) {
  const roadmap = live.roadmap;
  if (!roadmap) return;
  const plan = roadmapInfo(roadmap);
  const summary = plan.complete + " / " + roadmap.phases.length + (plan.hours ?
    " · " + (plan.partial ? t("от ","from ") : "≈ ") + hours(plan.hours) : "");
  const head = heading(t("План проекта","Roadmap"),roadmap.incomplete ? t("Часть плана","Partial plan") : summary);
  card.append(head);
  if (!roadmap.incomplete) {
    head.append(el("strong",plan.percent + "%","ls-positive"));
    card.append(segments(roadmap.phases.map(x => x.state)));
  } else card.append(el("small",t("Проверь формат и размер docs/roadmap.json.","Check the format and size of docs/roadmap.json.")));
  const list = el("div",null,"ls-plan");
  if (plan.complete) list.append(toggle(live,"done",t("Этапы завершены · ","Phases done · ") + plan.complete + "  ›",
    t("Свернуть завершённые","Hide completed") + "  ‹"));
  for (const [index,phase] of roadmap.phases.entries()) {
    if (phase.state === "done" && !live.expanded.has("done")) continue;
    const item = el("div",null,"ls-phase ls-" + phase.state);
    const review = phase.state === "review" && !roadmap.incomplete, running = phase.state === "running";
    const row = review ? button(null,() => live.review(index),"ls-line") : el("div",null,"ls-line");
    if (review) row.dataset.focus = "review/" + index;
    row.append(el("b",phase.name));
    if (review) row.append(el("small",t("Проверить","Review")));
    else if (running) row.append(el("small",phase.steps.length ?
      phase.steps.filter(step => step.done).length + " / " + phase.steps.length : t("В работе","Working")));
    else if (phase.state === "open" && phase.hours) row.append(el("small",hours(phase.hours)));
    item.append(row);
    if (running && phase.steps.length) {
      const current = phase.steps.find(step => !step.done);
      if (current) item.append(el("span","●  " + current.name));
      const later = phase.steps.filter(step => !step.done && step !== current);
      if (later.length) item.append(el("small",later.map(step => step.name).join(" · ")));
    }
    list.append(item);
  }
  if (roadmap.goal) list.append(el("div",roadmap.goal,"ls-goal"));
  card.append(list);
}
