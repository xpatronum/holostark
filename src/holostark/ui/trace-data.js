import {t} from "./i18n.js";
// Pure projection of one execution tree. The activity heads already include
// each reply's usage. Never add per-reply measurements to those totals.
import {forest, totals} from "./activity.js";

const key = item => item.execution + ":" + item.span_id;
const timeOrder = (a,b) => a.ts - b.ts || a.id.localeCompare(b.id);

export async function readTrace(load,previous = null) {
  const seen = new Set(), events = new Map(), runs = new Map();
  let before, first;
  do {
    const page = await load(before,before ? undefined : previous?.items.length);
    if (!first && previous && page.total >= previous.items.length) {
      if (page.trace_id !== previous.root.execution || page.executions[0]?.run !== previous.root.run) {
        throw Error(t("Изменился запуск задачи.","The task run changed."));
      }
      for (const row of previous.items) events.set(row.id,row);
    }
    first ??= page;
    if (page.trace_id !== first.trace_id || seen.has(before)) throw Error(t("Страница журнала изменилась.","The log page changed."));
    seen.add(before);
    for (const row of page.executions) runs.set(row.execution,row);
    for (const row of page.items) events.set(row.id,row);
    // New events may arrive out of order. An overlapping page is not
    // enough to stop until the number of unique records matches the server.
    if (events.size === first.total) break;
    before = page.next;
  } while (before);
  if (events.size < first.total) throw Error(t("Журнал загружен не полностью.","The log is incomplete."));
  return {trace_id:first.trace_id, task_id:first.task_id, executions:[...runs.values()], items:[...events.values()]};
}

// Count open intervals, including time spent waiting. Simultaneous endpoints
// are combined so an agent handing off to another cannot create a false peak.
export function peakOverlap(agents) {
  const edges = new Map();
  for (const a of agents) {
    edges.set(a.started_ms,(edges.get(a.started_ms) || 0) + 1);
    edges.set(a.end,(edges.get(a.end) || 0) - 1);
  }
  let peak = {count:0}, count = 0, last;
  for (const [ts,delta] of [...edges].sort(([a],[b]) => a-b)) {
    if (!delta) continue;
    if (count > peak.count || (count === peak.count && ts-last > peak.end-peak.ts)) {
      peak = {count,ts:last,end:ts};
    }
    count += delta;
    last = ts;
  }
  return peak;
}

// Both endpoints must reach the root without passing through the other.
// A missing parent or a malformed cycle cannot establish a peer relationship.
function independentBranch(node, other, root, byId) {
  for (let depth = 0; node && depth < byId.size; depth++) {
    if (node === other) return false;
    if (node === root) return true;
    node = byId.get(node.parent);
  }
  return false;
}

export function projectTrace(page, now = Date.now()) {
  const byId = new Map(), names = new Map(), aliases = new Map();
  const agents = forest(page.executions).map(({item,depth},index) => {
    const active = item.kind !== "final" && !["done","stopped"].includes(item.state);
    const end = Math.max(item.started_ms,item.ts,active ? now : 0);
    const short = item.role && item.agent.startsWith(item.role + "_") ? item.agent.slice(item.role.length+1) : item.agent;
    const agent = {...item, short, active, end, depth, index, calls:[], replies:[]};
    aliases.set(short,(aliases.get(short) || 0) + 1);
    byId.set(item.execution,agent);
    // Name-only links cannot identify one of several parallel instances.
    names.set(item.agent,names.has(item.agent) ? null : agent);
    return agent;
  });
  const root = byId.get(page.trace_id);
  if (!root) throw Error(t("Не найден запуск задачи.","Task run not found."));
  for (const agent of agents) {
    if (aliases.get(agent.short) > 1 || names.has(agent.short)) agent.short = agent.agent;
    if (!names.get(agent.agent)) agent.short += " · " + (agent.index + 1);
  }
  const sums = totals(agents.map(({usage}) => ({
    input_tokens:0,output_tokens:0,...usage,measured:usage ? 1 : 0,executions:1
  })));
  const items = [...new Map(page.items.map(row => [row.id,row])).values()].sort(timeOrder);
  const pairs = new Map(), calls = [], links = [], patches = [], models = [], contexts = [];
  for (const event of items) {
    const owner = byId.get(event.execution);
    if (!owner) throw Error(t("В журнале отсутствует исполнитель.","Agent missing from the log."));
    owner.end = Math.max(owner.end,event.ts);
    const row = {...event,owner};
    switch (event.kind) {
      case "tool.start":
      case "tool.result":
      case "agent.link": {
        const pair = pairs.get(key(event)) ?? {};
        if (row.kind === "tool.start") pair.start = row;
        else if (row.kind === "tool.result") pair.end = row;
        else {
          const target = row.target_execution ? byId.get(row.target_execution) : names.get(row.target);
          if (target?.agent === row.target) row.to = target;
          row.lateral = row.relation === "message" &&
            independentBranch(owner,row.to,root,byId) && independentBranch(row.to,owner,root,byId);
          pair.link = row;
          links.push(row);
        }
        pairs.set(key(event),pair);
        break;
      }
      case "patch.end": patches.push(row); break;
      case "model.usage": models.push(row); owner.replies.push(row); break;
      case "context.compacted": contexts.push(row); break;
    }
  }
  for (const {start,end,link} of pairs.values()) {
    if (!start && !end) continue;
    const duration = end?.duration_ms ?? (end?.ts >= start?.ts ? end.ts - start.ts : null);
    const call = {...(start || end),start,end,link,duration,outcome:end?.outcome};
    calls.push(call);
    if (start) call.owner.calls.push(call);
  }
  calls.sort(timeOrder);
  const start = Math.min(...agents.map(a => a.started_ms),items[0]?.ts ?? Infinity);
  const end = Math.max(...agents.map(a => a.end));
  return {root,byId,agents,sums,items,calls,links,patches,models,contexts,
    taskId:page.task_id,start,end,active:agents.some(a => a.active),peak:peakOverlap(agents)};
}

export function traceLog(trace) {
  const lines = trace.items.map(item => {
    const {agent,parent} = trace.byId.get(item.execution);
    return JSON.stringify({...item,agent,parent,task_id:trace.taskId}) + "\n";
  });
  return new Blob(lines,{type:"application/x-ndjson;charset=utf-8"});
}
