import {bind, t} from "./i18n.js";
import {el} from "./board-view.js";

// A private mailbox belongs to one configured monitor. Drafts never leave this tab until submission.
const states = () => ({
  open:t("Нужен ваш ответ","Your reply needed"), queued:t("В очереди","Queued"),
  sending:t("Проверка диалога и отправка","Checking conversation and sending"),
  sent:t("Доставка подтверждена","Delivery confirmed"), stale:t("Вопрос изменился или закрыт","Question changed or closed"),
  uncertain:t("Доставка не подтверждена. Проверьте чат вручную, повторной отправки не будет.",
    "Delivery unconfirmed. Check the chat manually. The agent will not send it again."),
  unavailable:t("Нет доступа к чату. Ответ не отправлен.","Chat unavailable. Reply unsent.")
});

class AnswerCard {
  constructor(box, item) {
    this.box = box;
    this.item = item;
    this.node = el("article");
    const title = el("header");
    this.status = el("strong");
    this.status.setAttribute("role","status");
    title.append(this.status,el("span",item.sender + " · " + item.subject));
    if (item.link) {
      const link = el("a",() => t("№ ","#") + item.reference + " ↗");
      link.href = item.link;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      title.append(link);
    }
    const channel = el("small",item.channel + " · " + item.received);
    const quote = this.quote = el("p");
    const input = this.input = el("textarea");
    bind(input,() => t("Ответ · ","Reply · ") + item.channel + " · " + item.subject,"aria-label");
    input.rows = 3;
    input.maxLength = 2000;
    bind(input,() => t("Напишите ответ от своего имени…","Write your reply…"),"placeholder");
    input.autocomplete = "off";
    input.oninput = () => { this.error = false; this.render(); };
    const footer = this.footer = el("div");
    this.hint = el("small");
    this.send = el("button",() => t("Отправить · ","Send · ") + item.channel);
    this.send.type = "button";
    this.send.onclick = () => this.submit();
    footer.append(this.hint,this.send);
    this.node.append(title,channel,quote,input,footer);
  }

  render() {
    const {status,question} = this.item;
    const open = status === "open" && Boolean(question);
    const paused = this.box.paused;
    this.node.dataset.status = status;
    bind(this.status,() => status==="queued" && paused ? t("В очереди до возобновления","Queued until resumed") : states()[status]);
    this.quote.textContent = question;
    this.quote.hidden = !question;
    this.input.hidden = this.footer.hidden = !open;
    if (!open) this.input.value = "";
    this.input.readOnly = Boolean(this.busy);
    this.send.disabled = !open || !this.box.loaded || paused || this.busy || !this.input.value.trim();
    bind(this.hint,() => this.busy ? t("Передаю ответ…","Sending reply…") : this.error ?
      t("Ответ не подтверждён. Проверьте статус перед повтором.","Reply unconfirmed. Check the status before trying again.") :
      (paused ? t("Отправка доступна после возобновления.","Resume to send a reply.") :
        t("Агент отправит ответ без правок · ","The agent will send this reply unchanged · ") + this.input.value.length + " / 2000"));
  }

  async submit() {
    if (this.send.disabled || this.busy) return;
    this.busy = true;
    this.render();
    try {
      const result = await this.box.request({id:this.item.id,answer:this.input.value});
      if (result.status !== "queued") throw Error();
      if (this.item.status === "open") this.item.status = "queued";
    } catch {
      this.error = true;
    } finally {
      this.busy = false;
      this.box.loaded = false;
      this.render();
      this.box.refresh();
    }
  }
}

export class AgentInbox {
  cards = new Map();
  constructor(feed, item) {
    this.feed = feed;
    this.id = item.id;
    this.name = item.name;
    this.node = el("details");
    this.summary = el("summary",() => this.name + t(" · Проверяю вопросы…"," · Checking questions…"));
    this.node.append(this.summary);
  }

  request(body, signal=AbortSignal.timeout(15000)) {
    return this.feed.request("/controls/"+encodeURIComponent(this.id)+"/inbox",body,signal);
  }

  show(visible, state) {
    this.node.hidden = !visible;
    const changed = this.state !== state || this.visible !== visible;
    if (!changed) return;
    this.visible = visible;
    this.state = state;
    this.paused = !["enabled","running"].includes(state);
    this.loaded = false;
    for (const card of this.cards.values()) card.render();
    this.refresh();
  }

  async refresh() {
    clearTimeout(this.timer);
    this.controller?.abort();
    if (!this.visible) return;
    const controller = this.controller = new AbortController();
    const timeout = setTimeout(()=>controller.abort(),7000);
    let pending = false;
    try {
      const items = await this.request(null,controller.signal);
      if (this.controller !== controller || controller.signal.aborted) return;
      this.loaded = true;
      const ids = new Set(items.map(item=>item.id));
      for (const [id,card] of this.cards) {
        if (ids.has(id)) continue;
        card.node.remove();
        this.cards.delete(id);
      }
      let count = 0;
      for (const item of items) {
        if (item.status==="open") count++;
        if (["sending","queued"].includes(item.status)) pending = true;
        let card = this.cards.get(item.id);
        if (!card) {
          card = new AnswerCard(this,item);
          this.cards.set(item.id,card);
          this.node.append(card.node);
        }
        card.item = item;
        card.render();
      }
      const total = items.length;
      const label = () => count ? t("Вопросы без ответа · ","Unanswered questions · ") + count :
        pending ? t("Есть ответы в очереди","Replies queued")
        : total ? t("История ответов · ","Reply history · ") + total : t("Новых вопросов нет","No new questions");
      bind(this.summary,() => this.name + " · " + label());
    } catch {
      if (this.controller !== controller) return;
      this.loaded = false;
      bind(this.summary,() => this.name + t(" · Очередь ответов недоступна"," · Reply queue unavailable"));
      for (const card of this.cards.values()) card.render();
    } finally {
      clearTimeout(timeout);
      if (this.controller === controller && this.visible)
        this.timer = setTimeout(()=>this.refresh(),pending ? 2500 : 12000);
    }
  }
}
