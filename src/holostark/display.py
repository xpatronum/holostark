"""Route explicit display requests from the user, never from generated prose."""
import re

from src.asr.live_signal import is_call, words
from src.harness.mask import ScreenCard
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

    @staticmethod
    def _command(text: str) -> str:
        tokens = words(text)
        if is_call(text):
            tokens = tokens[1:]
        if tokens[:1] in (["пожалуйста"], ["please"]):
            tokens = tokens[1:]
        if tokens[-1:] in (["пожалуйста"], ["please"]):
            tokens = tokens[:-1]
        return " ".join(tokens)

    async def navigate(self, text: str) -> bool:
        view = self.shortcuts.get(self._command(text))
        if not view:
            return False
        await self.output.send_json({"type": "navigate", "view": view})
        return True

    async def begin(self, text: str) -> bool:
        if not self._request.match(self._command(text)):
            return False
        await self.output.send_json({"type": "display", "view": "answer"})
        return True

    async def show(self, card: ScreenCard) -> None:
        await self.output.send_json({"type": "display", "view": "card", "title": card.title, "text": card.text})
