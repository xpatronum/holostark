// Public board data only. No project paths, message history or command output.
// Pace and roadmap conventions follow Claude Live Status (see docs/live-status.md).
import {forest} from "./activity.js";

export const cards = ["limits","ask","agents","ideas","roadmap"];

export function orderOf(saved) {
  return [...new Set([...(Array.isArray(saved) ? saved.filter(x => cards.includes(x)) : []),...cards])];
}

// A missing card should not cost an extra click or change its own saved position.
export function reorder(order, visible, card, offset) {
  const available = order.filter(key => visible.includes(key));
  const target = available[available.indexOf(card) + offset];
  if (!target || !available.includes(card)) return order;
  return order.map(key => key === card ? target : key === target ? card : key);
}

export const jobKey = item => item.run + "/" + item.execution;
export const openJob = item => !!item.execution && item.kind !== "final" &&
  ["working","blocked","queued"].includes(item.state);

export function jobsFor(agents, tasks, recent = [], run = "") {
  const selected = row => !run || row.run === run;
  const scoped = agents.filter(selected);
  const indexed = new Map(scoped.filter(row => row.execution).map(row => [jobKey(row),row]));
  // Supplement this panel only. The ordinary roster and usage totals stay unchanged.
  for (const row of recent) {
    if (row.kind !== "final" || !row.execution || !selected(row)) continue;
    const key = jobKey(row);
    if (!indexed.has(key)) indexed.set(key,row);
  }
  const jobs = [...indexed.values()];
  const current = jobs.filter(openJob).sort((a,b) => a.started_ms - b.started_ms || jobKey(a).localeCompare(jobKey(b)));
  const history = jobs.filter(item => !openJob(item)).sort((a,b) => b.ts - a.ts);
  const bound = new Set(current.filter(job => job.task_id).map(job => job.run + "/" + job.task_id));
  const queue = tasks.filter(task => !task.question_key && !["done","stopped"].includes(task.state)
    && !bound.has(task.run + "/" + task.id));
  const pending = tasks.filter(task => task.question_key && task.state === "blocked");
  const awaiting = tasks.filter(task => task.question_key && task.state === "working" && task.answer);
  const services = scoped.filter(item => !item.execution);
  const active = forest(current);
  return {indexed,active,history,queue,pending,awaiting,services,
    working:current.filter(job => job.state === "working").length,
    blocked:current.filter(job => job.state === "blocked").length,
    queued:current.filter(job => job.state === "queued").length};
}

export function remaining(job, now) {
  if (!openJob(job) || job.state !== "working") return null;
  const {percent,ts} = job.progress || {};
  const elapsed = now - job.started_ms;
  const measured = percent >= 20 && percent < 100 && ts > job.started_ms && ts <= now;
  const total = measured ? (ts - job.started_ms) * 100 / percent : job.typical_ms;
  if (!Number.isFinite(total) || elapsed < 0 || total <= elapsed) return null;
  return {ms:total - elapsed, source:measured ? "agent" : "history"};
}

export function quietFor(job, now) {
  const age = now - job.ts;
  return openJob(job) && job.state === "working" && age >= 90000 ? age : 0;
}

export function roadmapInfo({phases}) {
  let complete = 0, progress = 0, estimates = 0, planned = 0;
  const hours = [0,0];
  for (const phase of phases) {
    if (phase.state === "done") {
      complete++;
      progress++;
    } else if (phase.state !== "review") {
      planned++;
      const part = phase.state === "running" && phase.steps.length ?
        phase.steps.filter(step => step.done).length / phase.steps.length : 0;
      progress += part;
      if (phase.hours) {
        estimates++;
        hours[0] += phase.hours[0] * (1 - part);
        hours[1] += phase.hours[1] * (1 - part);
      }
    }
  }
  const percent = complete === phases.length ? 100 : Math.min(99,Math.round(progress * 100 / phases.length));
  return {complete,percent,hours:estimates && hours.every(Number.isFinite) ? hours : null,partial:estimates < planned};
}

export function quotaInfo(limits, now) {
  const stale = !limits?.observed_ms || limits.stale || now - limits.observed_ms >= 900000;
  const windows = (limits?.windows || []).map(w => {
    const left = w.resets_ms - now;
    const expired = w.expired || left <= 0;
    const duration = w.minutes * 60000;
    // Freeze the measured pace at observation time. An idle browser must not
    // improve the forecast just because the user kept the panel open.
    const elapsed = duration - (w.resets_ms - limits.observed_ms);
    const percent = w.used_percent >= 100 ? 100 : Math.min(99,Math.round(w.used_percent));
    const age = Math.max(0,now - limits.observed_ms);
    const full = w.used_percent > 0 ? (100 - w.used_percent) * elapsed / w.used_percent - age : Infinity;
    const estimate = !stale && !expired && (percent === 100 || (elapsed >= duration * .1 && full > 0));
    return {...w,left,expired,percent,estimate,full};
  });
  const eligible = windows.filter(w => w.estimate);
  const first = eligible.filter(w => w.full < w.left).sort((a,b) => a.full - b.full)[0];
  return {stale,windows,first,lasts:eligible.length > 0 && eligible.length === windows.length && !first};
}

// Store opaque, non-secret UI keys, never suggestion text, in browser preferences.
function keyFor(text) {
  let hash = 2166136261;
  for (let i=0;i<text.length;i++) hash = Math.imul(hash ^ text.charCodeAt(i),16777619);
  return (hash >>> 0).toString(36);
}

export function suggestions(agents, discarded) {
  const groups = new Map();
  for (const agent of agents) {
    if (agent.kind !== "final" || !agent.execution) continue;
    for (const text of agent.suggestions || []) {
      const key = keyFor(jobKey(agent) + "\n" + text);
      if (discarded.includes(key)) continue;
      if (!groups.has(agent.run)) groups.set(agent.run,[]);
      groups.get(agent.run).push({key,text,agent:agent.agent});
    }
  }
  return groups;
}

// Watch transitions, not initial values. A route change or reconnect is a new baseline.
export function noticeState(model) {
  return {
    active:new Map(model.active.map(({item}) => [jobKey(item),item.state])),
    pending:new Set(model.pending.map(task => task.run + "/" + task.id)),
    final:new Set(model.history.map(jobKey)),
  };
}

export function notice(before, after) {
  if (!before) return null;
  for (const id of after.pending) if (!before.pending.has(id)) return "question";
  for (const [id,state] of after.active) {
    if (state === "blocked" && before.active.get(id) !== state) return "question";
  }
  for (const id of after.final) if (before.active.has(id)) return "finish";
  return null;
}
