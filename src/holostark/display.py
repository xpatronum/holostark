"""Route explicit display requests from the user, never from generated prose."""
import re

from .commands import is_call, words
from src.harness.mask import ScreenCard, ScreenReport
from .mask import IOutput


class HoloStar:
    """One screen on the existing dialogue connection."""

    _request = re.compile(
        r"^(?:выведи|покажи|отобрази|вывести|показать)\b.*?\bна экран(?:е)?\b"
        r"|^(?:show|display|put)\b.*?\bon (?:the |my )?screen\b"
    )
    shortcuts = {
        "открой экран": "screen", "покажи экран": "screen", "open screen": "screen",
        "покажи агентов": "agents", "покажи агентов на экране": "agents", "show agents": "agents",
        "выведи на экран агентов": "agents", "покажи на экране агентов": "agents",
        "выведи это на экран": "last", "покажи это на экране": "last",
        "вернись к диалогу": "voice", "закрой экран": "voice", "close screen": "voice",
        "покажи последний ответ": "last", "покажи последний ответ на экране": "last",
        "выведи последний ответ на экран": "last", "выведи на экран последний ответ": "last",
        "покажи на экране последний ответ": "last", "show last answer": "last",
    }

    def __init__(self, output: IOutput):
        self.output = output
        self.wake_name = None

    def _command(self, text: str) -> str:
        tokens = words(text)
        if self.wake_name and is_call(text, self.wake_name):
            tokens = tokens[len(words(self.wake_name)):]
        elif is_call(text):
            tokens = tokens[1:]
        if tokens[:1] in (["пожалуйста"], ["please"]):
            tokens = tokens[1:]
        if tokens[-1:] in (["пожалуйста"], ["please"]):
            tokens = tokens[:-1]
        return " ".join(tokens)

    async def navigate(self, text: str) -> str | None:
        view = self.shortcuts.get(self._command(text))
        if view:
            await self.output.send_json({"type": "navigate", "view": view})
        return view

    async def begin(self, text: str) -> bool:
        if not self._request.match(self._command(text)):
            return False
        await self.output.send_json({"type": "display", "view": "answer"})
        return True

    async def show(self, card: ScreenCard | ScreenReport) -> None:
        if isinstance(card, ScreenReport):
            await self.output.send_json({"type": "display", "view": "report", "report": card.report})
            return
        await self.output.send_json({"type": "display", "view": "card", "title": card.title, "text": card.text})


class WorkspaceScreen(HoloStar):
    """Add shortcuts for persisted projects without changing the standalone display."""

    shortcuts = {
        **HoloStar.shortcuts,
        "открой доску": "workspace", "покажи доску": "workspace", "покажи проекты": "workspace",
        "открой аналитику": "analytics", "покажи графики": "analytics",
        "открой проекты": "workspace", "show analytics": "analytics",
        "покажи задачи": "tasks", "покажи задачи на доске": "tasks", "покажи задачи на экране": "tasks",
        "покажи агентов": "roster", "покажи агентов на доске": "roster",
        "покажи агентов на экране": "roster", "покажи запуски": "agents",
        "show board": "workspace", "show tasks": "tasks", "show agents": "roster",
    }


class BacklogScreen(WorkspaceScreen):
    """The shortcut only opens a review dialog. It cannot submit a task."""

    shortcuts = {
        **WorkspaceScreen.shortcuts,
        "в бэклог": "backlog", "в беклог": "backlog", "в backlog": "backlog",
        "отправь в бэклог": "backlog", "отправь в беклог": "backlog",
        "добавь в бэклог": "backlog", "добавь в беклог": "backlog",
    }
