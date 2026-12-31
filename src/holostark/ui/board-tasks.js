import {t} from "./i18n.js";
import {badge, BoardError, channelPath, channelTitle, date, el} from "./board-view.js";

export function renderInbox(board,questions,pending) {
  const container = board.$("questions");
  const historyOpen = container.querySelector("details")?.open;
  container.replaceChildren();
  const group = rows => {
    const grid = el("div",null,"replies");
    for (const row of rows) {
      const card = el("button",null,"card");
      const channel = board.channels.find(c => c.run === row.run);
      const source = [row.agent,!board.run && channel?.project.title,channelTitle(channel),date.format(row.ts)];
      card.append(el("small",source.filter(Boolean).join(" · ")),el("strong",row.title));
      if (row.state === "blocked") {
        const preview = row.body.trim();
        if (preview) card.append(el("span",preview,"preview"));
        card.append(el("span",t("Ответить →","Reply →"),"respond"));
      } else card.append(badge(row));
      card.onclick = () => board.details(row);
      grid.append(card);
    }
    return grid;
  };
  if (pending.length) container.append(group(pending));
  else container.append(el("p",t("Сейчас от вас ничего не требуется.","Nothing needs your attention right now."),"muted"));
  const answered = questions.filter(item => item.state === "working");
  if (answered.length) container.append(el("h2",t("Ждём подтверждения от агентов","Awaiting confirmation from agents")),group(answered));
  const closed = questions.filter(item => ["done","stopped"].includes(item.state));
  if (closed.length) {
    const history = el("details");
    history.open = !!historyOpen;
    history.append(el("summary",t("Завершённые вопросы · ","Closed questions · ") + closed.length),group(closed));
    container.append(history);
  }
}

export function channelDestination(board,run) {
  const channel = board.channels.find(c => c.run === run);
  if (!channel) return null;
  const path = channelPath(channel);
  // Different projects can have the same title and default channel.
  return board.channels.some(c => c.run !== run && channelPath(c) === path) ? path + " · " + run : path;
}

export function openQuestion(board,item) {
  const {id,run,revision} = item;
  let input;
  const save = async () => {
    const answer = input.value.trim();
    if (!answer) throw new BoardError("Введите ответ.","Enter a reply.");
    const current = board.data.tasks.find(row => row.id === id && row.run === run);
    if (!current || current.revision !== revision || current.state !== "blocked") {
      throw new BoardError("Вопрос изменился. Откройте его заново, чтобы увидеть актуальный статус.",
        "This question changed. Reopen it to see its current status.");
    }
    input.readOnly = true;
    try {
      const row = await board.feed.request("/questions/answer",{run,id,revision,answer},AbortSignal.timeout(9000));
      if (row?.id !== id || row.run !== run || row.revision !== revision + 1 ||
          row.state !== "working" || row.answer !== answer) throw Error();
    } catch {
      throw new BoardError("Не удалось подтвердить ответ. Проверьте статус вопроса перед повтором.",
        "Could not confirm your reply. Check the question status before trying again.");
    } finally {
      input.readOnly = false;
    }
  };
  const pending = board.native && item.state === "blocked" && !item.answer;
  const fields = board.modal(() => t("Вопрос от ","Question from ") + item.agent,pending ? save : null,
    () => t("Передать ответ агенту","Send reply to agent"));
  fields.append(el("small",() => channelDestination(board,run) ?? run),el("strong",item.title),badge(item));
  fields.append(el("p",item.body));
  if (item.answer) {
    fields.append(el("strong",() => t("Ваш ответ","Your reply")),el("p",item.answer));
    if (item.state === "working") fields.append(el("small",() => t(
      "Ответ доступен агенту. Подтверждения обработки пока нет.",
      "The agent can see your reply. It has not yet acknowledged it.")));
    if (item.state === "done") fields.append(el("small",() => item.agent +
      t(" закрыл вопрос · "," closed this question · ") + date.format(item.ts)));
  }
  if (pending) {
    input = board.field(() => t("Ваш ответ","Your reply"),"textarea",1600);
    input.required = true;
    input.rows = 4;
    if (!board.narrow) input.focus();
  }
}
