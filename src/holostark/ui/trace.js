import {bind, localize, onLanguageChange, t} from "./i18n.js";
import {readTrace,projectTrace,traceLog} from "./trace-data.js";
import {TraceLog} from "./trace-log.js";
import {overview,clock} from "./trace-timeline.js";

// The board changefeed carries compact activity heads only. Fetch full pages on
// demand and refresh while this task is running and its dialog is visible.
export function openTrace(host,board,item,signal) {
  const root = host.attachShadow({mode:"open"});
  root.append(board.$("traceTemplate").content.cloneNode(true));
  localize(root);
  const $ = id => root.getElementById(id);
  const {run,execution} = item;
  const show = row => board.executions.show(row);
  const view = new TraceLog($,show,signal);
  let current, timer, loading = false;
  function refreshTasks() {
    if (!current) return;
    const tasks = board.data.tasks.filter(t => t.run === run);
    const task = current.taskId && tasks.find(t => t.id === current.taskId);
    $("task").hidden = !task;
    if (task) $("task").onclick = () => board.details(task);
    // This is the agent's current inbox, not evidence about an earlier run.
    const names = new Set(board.roster.filter(row => row.run === run && current.byId.has(row.execution)).map(row => row.agent));
    const waiting = tasks.filter(t => t.question_key && t.state === "blocked" && names.has(t.agent));
    $("question").hidden = !waiting.length;
    if (waiting.length) {
      const first = waiting[0];
      $("question").textContent = waiting.length === 1 ?
        t("Сейчас ","") + first.agent + t(" ждёт ответа · "," needs your input · ") + first.title + " →" :
        t("Ждут ответа · ","Needs your input · ") + waiting.length + " →";
      $("question").onclick = () => waiting.length === 1 ? board.question(first) : board.navigate("questions",run);
    }
  }
  $("back").onclick = () => {
    const row = current?.byId.get(execution) || (item.agent ? item : null);
    if (row) show(row);
    else board.$("sheet").close();
  };
  $("copy").onclick = async () => {
    const url = new URL(location.href);
    url.hash = "board?" + new URLSearchParams({run,trace:execution});
    try {
      await navigator.clipboard.writeText(url.href);
      bind($("copy"),() => t("Скопировано","Copied"));
    } catch {
      bind($("copy"),() => t("Нет доступа","Access denied"));
    }
  };
  $("download").onclick = () => {
    if (!current) return;
    const link = document.createElement("a");
    link.href = URL.createObjectURL(traceLog(current));
    link.download = "holostark-" + current.root.execution + ".jsonl";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href),1000);
  };
  const page = (before,known) => {
    const query = new URLSearchParams({run,execution});
    if (before) query.set("before",before);
    if (known != null) query.set("known",known);
    return board.feed.request("/traces?" + query,null,AbortSignal.any([signal,AbortSignal.timeout(10000)]));
  };
  async function refresh() {
    if (loading || signal.aborted || document.hidden) return;
    clearTimeout(timer);
    loading = $("reload").disabled = true;
    const wasActive = current?.active;
    try {
      const result = await readTrace(page,current);
      if (signal.aborted) return;
      const trace = projectTrace(result);
      overview($,trace);
      view.update(trace,current ? null : execution);
      current = trace;
      refreshTasks();
      $("sync").removeAttribute("data-error");
      const sampled = Date.now();
      bind($("sync"),() => (trace.active ? t("Обновляется · ","Updating · ") : t("Загружено · ","Loaded · ")) + clock(sampled));
    } catch (error) {
      if (signal.aborted) return;
      $("sync").toggleAttribute("data-error",true);
      bind($("sync"),() => current ? t("Показаны последние доступные данные.","Showing the last available data.") :
        t("Не удалось получить журнал. Повторите загрузку.","Could not fetch the log. Try refreshing."));
      console.warn("Trace unavailable",error.name);
    } finally {
      loading = $("reload").disabled = false;
      // One last poll lets a delayed tool result follow a final status receipt.
      if (!signal.aborted && (current?.active || wasActive)) timer = setTimeout(refresh,5000);
    }
  }
  const unsubscribe = onLanguageChange(() => {
    localize(root);
    if (!current) return;
    overview($,current);
    view.update(current);
    refreshTasks();
  });
  signal.addEventListener("abort",() => {
    unsubscribe();
    clearTimeout(timer);
  },{once:true});
  document.addEventListener("visibilitychange",() => {
    if (!document.hidden && (!current || current.active)) refresh();
  },{signal});
  $("reload").onclick = refresh;
  refresh();
  return refreshTasks;
}
