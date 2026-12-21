// A private mailbox belongs to one configured monitor. Drafts never leave this tab until submission.
const states = {
  open:"Нужен ваш ответ", queued:"В очереди", sending:"Проверка диалога и отправка",
  sent:"Доставка подтверждена", stale:"Вопрос изменился или закрыт",
  uncertain:"Доставка не подтверждена. Проверьте чат вручную, повторной отправки не будет.",
  unavailable:"Нет доступа к чату. Ответ не отправлен."
};

function text(tag, value = "") {
  const node = document.createElement(tag);
  node.textContent = value;
  return node;
}

class AnswerCard {
  constructor(box, item) {
    this.box = box;
    this.item = item;
    this.node = text("article");
    const title = text("header");
    this.status = text("strong");
    this.status.setAttribute("role","status");
    title.append(this.status,text("span",item.sender + " · " + item.subject));
    if (item.link) {
      const link = text("a","№ " + item.reference + " ↗");
      link.href = item.link;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      title.append(link);
    }
    const channel = text("small",item.channel + " · " + item.received);
    const quote = this.quote = text("p");
    const input = this.input = text("textarea");
    input.setAttribute("aria-label","Ответ · " + item.channel + " · " + item.subject);
    input.rows = 3;
    input.maxLength = 2000;
    input.placeholder = "Напишите ответ от своего имени…";
    input.autocomplete = "off";
    input.oninput = () => { this.error = ""; this.render(); };
    const footer = this.footer = text("div");
    this.hint = text("small");
    this.send = text("button","Отправить · " + item.channel);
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
    this.status.textContent = status==="queued" && paused ? "В очереди до возобновления" : states[status];
    this.quote.textContent = question;
    this.quote.hidden = !question;
    this.input.hidden = this.footer.hidden = !open;
    if (!open) this.input.value = "";
    this.input.readOnly = Boolean(this.busy);
    this.send.disabled = !open || !this.box.loaded || paused || this.busy || !this.input.value.trim();
    this.hint.textContent = this.busy ? "Передаю ответ…" : this.error ||
      (paused ? "Отправка доступна после возобновления." :
        "Агент отправит ответ без правок · " + this.input.value.length + " / 2000");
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
      this.error = "Ответ не подтверждён. Проверьте статус перед повтором.";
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
    this.node = text("details");
    this.summary = text("summary",this.name + " · Проверяю вопросы…");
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
      const label = count ? "Вопросы без ответа · " + count : pending ? "Есть ответы в очереди"
        : items.length ? "История ответов · " + items.length : "Новых вопросов нет";
      this.summary.textContent = this.name + " · " + label;
    } catch {
      if (this.controller !== controller) return;
      this.loaded = false;
      this.summary.textContent = this.name + " · Очередь ответов недоступна";
      for (const card of this.cards.values()) card.render();
    } finally {
      clearTimeout(timeout);
      if (this.controller === controller && this.visible)
        this.timer = setTimeout(()=>this.refresh(),pending ? 2500 : 12000);
    }
  }
}
