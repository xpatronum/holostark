import {label, language, t} from "./i18n.js";
import {el} from "./board-view.js";
import {channelDestination} from "./board-tasks.js";
import {agentsCard, askCard, button, icon, ideasCard, limitsCard, roadmapCard} from "./live-cards.js";
import {cards, jobsFor, notice, noticeState, orderOf, reorder} from "./live-model.js";

const prefKey = "holostark.live.v1";
const painters = {limits:limitsCard,ask:askCard,agents:agentsCard,ideas:ideasCard,roadmap:roadmapCard};

function preferences() {
  let prefs;
  try { prefs = JSON.parse(localStorage.getItem(prefKey)); } catch {}
  return {open:prefs?.open !== false,sound:prefs?.sound === true,order:orderOf(prefs?.order),
    discarded:Array.isArray(prefs?.discarded) ? prefs.discarded.filter(id => typeof id === "string").slice(-150) : []};
}

export class LiveStatus {
  prefs = preferences();
  selected = new Set();
  expanded = new Set();
  online = true;
  clocks = [];
  drawer = false;

  constructor(board) {
    this.board = board;
    const $ = this.$ = board.$;
    this.list = $("liveCards");
    this.panel = $("liveStatus");
    $("liveToggle").onclick = () => {
      if (this.docked) this.save({open:!this.prefs.open});
      else this.drawer = !this.drawer;
      this.sync();
      if (this.drawer) $("liveClose").focus();
    };
    $("liveClose").onclick = $("liveShade").onclick = () => {
      if (this.docked) this.save({open:false});
      this.drawer = false;
      this.sync();
      $("liveToggle").focus();
    };
    $("liveReset").onclick = () => {
      this.save({order:cards});
      this.draw();
    };
    this.panel.addEventListener("keydown",event => {
      if (!this.drawer || event.key !== "Tab" || $("sheet").open) return;
      const links = this.panel.querySelectorAll("button:enabled,input:enabled,a[href]");
      if (board.root.activeElement === (event.shiftKey ? links[0] : links[links.length-1])) {
        event.preventDefault();
        (event.shiftKey ? links[links.length-1] : links[0]).focus();
      }
    });
    // Browsers require a gesture in each new tab before they can play alerts.
    board.root.addEventListener("pointerdown",() => {
      if (this.prefs.sound && this.running && this.audio?.state !== "running") this.enableSound();
    });
  }

  save(change) {
    Object.assign(this.prefs,change);
    try { localStorage.setItem(prefKey,JSON.stringify(this.prefs)); } catch {}
  }

  resize(width) {
    const docked = width >= 1200;
    if (this.docked === docked) return;
    this.docked = docked;
    this.drawer = false;
    this.sync();
  }

  dismiss() {
    if (this.drawer) this.$("liveClose").click();
  }

  connected(ok) {
    if (ok === this.online) return;
    this.online = ok;
    this.previous = ok && this.running ? noticeState(this.model) : null;
    if (this.running) this.draw();
  }

  sync() {
    const {board,$} = this;
    // BoardFeed restarts with a full snapshot after the tab was hidden. Treat
    // that first response as a baseline instead of ringing for old events.
    if (board.host.hidden || document.hidden) this.online = false;
    const available = !board.host.hidden && ["board","agents"].includes(board.tab);
    const open = available && (this.docked ? this.prefs.open : this.drawer);
    const overlay = open && !this.docked;
    this.panel.hidden = !open;
    $("liveToggle").hidden = !available;
    $("liveToggle").setAttribute("aria-expanded",String(open));
    $("liveShade").hidden = !overlay;
    $("shell").classList.toggle("ls-docked",!!(open && this.docked));
    $("pane").inert = overlay;
    $("rail").inert = overlay || !$("shell").classList.contains("menu");
    this.panel.setAttribute("role",overlay ? "dialog" : "complementary");
    if (overlay) this.panel.setAttribute("aria-modal","true");
    else this.panel.removeAttribute("aria-modal");

    const scope = board.run;
    if (scope !== this.scope || !open || document.hidden) {
      this.stop();
      if (scope !== this.scope) {
        this.scope = scope;
        this.expanded.clear();
        this.selected.clear();
        this.list.scrollTop = 0;
      }
    }
    if (!open || document.hidden || !board.data.revision || this.running) return;
    this.running = true;
    this.sample();
    if (overlay && !this.panel.contains(board.root.activeElement)) $("liveClose").focus();
    this.refresh();
    this.poll = setInterval(() => this.refresh(),30000);
    this.tick = setInterval(() => this.clocks.forEach(update => update(Date.now())),1000);
  }

  stop() {
    if (!this.running) return;
    clearInterval(this.poll);
    clearInterval(this.tick);
    this.request?.abort();
    this.request = null;
    this.running = this.failed = false;
    this.clocks = [];
    this.previous = this.signature = this.extra = null;
    this.model = this.jobs = null;
    this.list.replaceChildren();
  }

  update() {
    const same = this.running && this.scope === this.board.run;
    this.sync();
    if (same && this.running) this.sample();
  }

  sample() {
    const {board} = this;
    const tasks = board.data.tasks.filter(task => !board.run || task.run === board.run);
    this.model = jobsFor(board.agents,tasks,board.data.live_recent,board.run);
    this.jobs = this.model.indexed;
    if (this.online) {
      const current = noticeState(this.model);
      const event = notice(this.previous,current);
      if (event) this.play(event);
      this.previous = current;
    }
    // A counter sample updates the clocks and token labels in place. Leave focused
    // controls, figures and expanded lists alone.
    const {active,history,services} = this.model;
    const visible = [...active.map(row => row.item),...history,...services];
    const signature = JSON.stringify([board.data.board_revision,language(),visible.map(item => [
      item.run,item.agent,item.execution,item.title,item.preview,item.state,item.kind === "final",
      item.progress,item.suggestions,item.typical_ms,item.parent,item.role
    ])]);
    if (signature !== this.signature) {
      this.signature = signature;
      this.draw();
    } else this.clocks.forEach(update => update(Date.now()));
  }

  async refresh() {
    if (this.request) return;
    const request = this.request = new AbortController();
    const project = this.board.project?.id;
    const query = project ? "?project=" + encodeURIComponent(project) : "";
    try {
      const signal = AbortSignal.any([request.signal,AbortSignal.timeout(8000)]);
      const extra = await this.board.feed.request("/live-status" + query,null,signal);
      if (request.signal.aborted) return;
      const changed = !this.extra || this.extra.project !== extra.project ||
        JSON.stringify(this.extra.roadmap) !== JSON.stringify(extra.roadmap);
      this.extra = extra;
      this.failed = false;
      if (changed) this.draw();
      else this.updateLimits();
    } catch {
      if (!request.signal.aborted) {
        this.failed = true;
        this.updateLimits();
      }
    } finally {
      if (this.request === request) this.request = null;
    }
  }

  updateLimits() {
    const card = this.list.querySelector('[data-live="limits"] .ls-content');
    if (!card) return;
    card.replaceChildren();
    limitsCard(this,card);
  }

  get project() {
    return this.board.data.projects.find(project => project.id === this.extra?.project &&
      (!this.board.run || this.board.project?.id === project.id));
  }

  get roadmap() {
    return this.project && this.extra?.roadmap;
  }

  draw() {
    if (!this.running) return;
    const {board,$} = this;
    const scope = board.project?.title || t("Все проекты","All projects");
    $("liveScope").textContent = this.online ? scope : t("Нет связи","Offline");
    $("liveScope").title = scope;
    this.panel.classList.toggle("ls-offline",!this.online);
    const focus = board.root.activeElement?.dataset.focus;
    const top = this.list.scrollTop;
    this.clocks = [];
    const nodes = [];
    for (const key of this.prefs.order) {
      const card = el("section",null,"ls-card"), content = el("div",null,"ls-content");
      card.dataset.live = key;
      painters[key](this,content);
      if (!content.childElementCount) continue;
      card.append(content);
      nodes.push(card);
    }
    const visible = nodes.map(node => node.dataset.live);
    for (const [index,node] of nodes.entries()) {
      const key = visible[index];
      const controls = el("div",null,"ls-order");
      for (const offset of [-1,1]) {
        const name = offset < 0 ? t("Переместить выше","Move up") : t("Переместить ниже","Move down");
        const move = icon("chevron",name,() => {
          this.save({order:reorder(this.prefs.order,visible,key,offset)});
          this.draw();
          this.list.querySelector('[data-live="' + key + '"]')?.scrollIntoView({block:"nearest"});
        });
        move.dataset.focus = key + offset;
        move.disabled = !visible[index+offset];
        controls.append(move);
      }
      node.append(controls);
    }
    this.list.replaceChildren(...nodes);
    this.list.scrollTop = top;
    if (focus) {
      const next = [...this.list.querySelectorAll("[data-focus]")].find(node => node.dataset.focus === focus);
      const target = next?.disabled ? next.parentElement.querySelector("button:enabled") : next;
      (target || $("liveClose")).focus({preventScroll:true});
    }
  }

  async enableSound() {
    try {
      this.audio ||= new AudioContext();
      if (this.audio.state !== "running") await this.audio.resume();
      this.soundError = false;
    } catch {
      this.soundError = true;
    }
  }

  async toggleSound() {
    this.save({sound:!this.prefs.sound});
    this.soundError = false;
    if (this.prefs.sound) {
      await this.enableSound();
      this.play("finish");
    }
    this.draw();
  }

  play(event) {
    if (!this.prefs.sound || this.audio?.state !== "running") return;
    const context = this.audio, at = context.currentTime;
    const tone = context.createOscillator(), gain = context.createGain();
    tone.frequency.value = event === "question" ? 880 : 620;
    gain.gain.setValueAtTime(0,at);
    gain.gain.linearRampToValueAtTime(.055,at+.008);
    gain.gain.exponentialRampToValueAtTime(.0001,at+.24);
    tone.connect(gain).connect(context.destination);
    tone.start(at);
    tone.stop(at+.25);
  }

  draft(run, text) {
    if (!text || !this.board.channels.some(channel => channel.run === run)) return;
    const previous = this.board.drafts.get(run) || "";
    const value = [previous,text].filter(Boolean).join("\n\n");
    if (value.length > this.$("message").maxLength) {
      const fields = this.board.modal(() => t("Черновик слишком длинный","Draft too long"));
      fields.append(el("p",t("Текущий черновик сохранён. Скопируй нужную часть предложения.",
        "Your existing draft was kept. Copy the part you want.")));
      const manual = el("textarea");
      manual.value = text;
      manual.readOnly = true;
      fields.append(manual);
      manual.select();
      return;
    }
    this.board.drafts.set(run,value);
    this.board.navigate("messages",run);
  }

  review(index) {
    const project = this.project?.id;
    const roadmap = this.roadmap;
    const phase = roadmap?.phases[index];
    if (!project || !roadmap || roadmap.incomplete || phase?.state !== "review") return;
    const destination = () => this.project?.chats.find(chat => !this.board.run || chat.run === this.board.run)?.run;
    const run = destination();
    const snapshot = JSON.stringify(phase);
    const fields = this.board.modal(() => t("Проверка этапа","Review phase"));
    if (run) fields.append(el("small",() => channelDestination(this.board,run) ?? run));
    fields.append(el("strong",phase.name));
    for (const step of phase.steps) fields.append(el("p",(step.done ? "✓ " : "○ ") + step.name));
    fields.append(el("p",t("Подтверждение можно отредактировать в обсуждении. План останется без изменений.",
      "Edit the approval in the discussion before sending. This keeps the roadmap unchanged.")));
    if (!run) return;
    const approve = button(t("Подготовить черновик","Draft approval"),() => {
      // The dialog may outlive several refreshes. Phase names need not be unique.
      const current = this.roadmap;
      if (project !== this.project?.id || run !== destination() || !current || current.incomplete ||
          JSON.stringify(current.phases[index]) !== snapshot) {
        approve.disabled = true;
        label(this.$("error"),"План изменился. Открой этап заново для проверки. Черновик остался без изменений.",
          "The roadmap changed. Reopen the phase to review it. Your draft is unchanged.");
        return;
      }
      this.$("sheet").close();
      this.draft(run,t("Подтверждаю этап «","I approve the phase “") + phase.name + t("».","”."));
    },"primary");
    fields.append(approve);
  }
}
