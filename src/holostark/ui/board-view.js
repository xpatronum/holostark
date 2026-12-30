import {bind, locale, serverMessage, t} from "./i18n.js";

export const states = new Map([
  ["queued",() => t("В очереди","Queued")],
  ["working",() => t("В работе","In progress")],
  ["blocked",() => t("Нужна проверка","Needs review")],
  ["done",() => t("Готово","Done")],
  ["stopped",() => t("Остановлено","Stopped")]
]);
const questionStates = new Map([
  ["blocked",() => t("Ждёт ответа","Awaiting reply")],
  ["working",() => t("Ответ сохранён","Reply saved")],
  ["done",() => t("Решено","Resolved")],
  ["stopped",() => t("Закрыто","Closed")]
]);

// Keep formatters off the hot path when counters update many times per second.
export function formatter(Format, options) {
  const cache = new Map();
  return {
    format(value) {
      if (Format === Intl.DateTimeFormat && !Number.isFinite(new Date(value).getTime())) return "—";
      const key = locale();
      if (!cache.has(key)) cache.set(key,new Format(key,options));
      return cache.get(key).format(value);
    }
  };
}
export const date = formatter(Intl.DateTimeFormat,{day:"numeric",month:"short",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
export const number = formatter(Intl.NumberFormat,{useGrouping:"always"});

// The first channel of a native project is created by the server.
export function channelTitle(channel, project = channel?.project) {
  return project && channel?.run === project.id && channel.title === "Общий"
    ? t("Общий","General") : channel?.title;
}

export function channelPath(channel, project = channel.project) {
  return project.title + " / " + channelTitle(channel,project);
}

export function roleLabel(role) {
  return role === "Агент" ? t("Агент","Agent") : role;
}

// A failed submission stays on screen while the user edits the draft.
export class BoardError extends Error {
  constructor(ru,en) {
    super(ru);
    this.en = en;
  }
}

export function boardMessage(error) {
  return error instanceof BoardError ? t(error.message,error.en) : serverMessage(error.message);
}

// A callback keeps a label live in an open dialog. Values from agents stay plain text.
export function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (typeof text === "function") bind(node,text);
  else if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

export function link(label, tab, run = "") {
  const node = el("a",label);
  const params = new URLSearchParams({tab});
  if (run) params.set("run",run);
  node.href = "#board?" + params;
  return node;
}

export function badge(item) {
  const labels = item.question_key ? questionStates : states;
  const resolved = item.question_key && item.answer && item.state === "done";
  const node = el("span",resolved ? () => t("Ответ учтён","Reply acknowledged") : labels.get(item.state) || item.state,"status");
  node.dataset.state = item.state;
  return node;
}

export function options(select, rows, current = "") {
  select.replaceChildren(...rows.map(([key,title]) =>
    typeof title === "function" ? bind(new Option("",key),title) : new Option(title,key)));
  if (rows.some(([key]) => key === current)) select.value = current;
}
