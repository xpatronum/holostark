"""One private conversation per socket, with independent token and PCM streams."""
import asyncio
from collections import deque
from contextlib import aclosing, suppress
import time
import logging

from src.harness.mask import (
    AgentRequest, ApprovalRequired, IAgentHarness, StopStatus, SubagentStarted, TextDelta,
    ToolCompleted, ToolStarted, TurnCompleted,
    ScreenCard,
)
from src.tts.mask import ISpeechProvider
from .config import SpeechSettings
from .speech import Phrases as Phrases, SpeechPipeline
from .errors import ProviderError
from .mask import IDisplay, IEventSink, IOutput

log = logging.getLogger(__name__)

SYSTEM = (
    "Ты Джарвис, голосовой ассистент HoloStark. Отвечай естественно, на языке "
    "собеседника, по умолчанию по-русски. Начинай с короткой законченной фразы. "
    "Обычно достаточно одного-трёх предложений. Пиши для произнесения вслух. "
    "Не используй разметку и служебные теги. Не выдумывай результаты действий."
)


class Conversation:
    def __init__(self, socket: IOutput, harness: IAgentHarness, speech: ISpeechProvider | None,
                 milestone: IEventSink, history_turns: int = 6, *, speech_settings: SpeechSettings | None = None):
        self.socket, self.harness, self.speech = socket, harness, speech
        self._speech_settings = speech_settings or SpeechSettings()
        self._pipeline: SpeechPipeline | None = None
        self.history = deque(maxlen=history_turns * 2)
        self._events = milestone
        self._remote_status: StopStatus | None = None
        self.task = None
        self.lock = asyncio.Lock()
        self.display: IDisplay | None = None

    def milestone(self, stage: str):
        try:
            self._events(stage)
        except Exception as exc:
            # A broken optional sink cannot suppress a reply or expose exception details.
            log.warning("Activity sink failed (%s)", type(exc).__name__)

    def _remote_result(self):
        if self._remote_status is None:
            return {}
        status, self._remote_status = self._remote_status, None
        return {"remote_status": status.value}

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    def set_speech(self, speech: ISpeechProvider | None) -> None:
        if self.busy:
            raise ProviderError("Дождитесь завершения ответа.")
        self.speech = speech

    async def cancel(self, notify=True):
        async with self.lock:
            await self._cancel(notify)

    async def reset(self):
        async with self.lock:
            await self._cancel(True)
            self.history.clear()

    async def close(self):
        async with self.lock:
            await self._cancel(False)
            self.history.clear()
            await self.harness.close()

    async def _cancel(self, notify):
        if self.task:
            if self._pipeline:
                self._pipeline.cancel()
            self.task.cancel()
            with suppress(asyncio.CancelledError, OSError, RuntimeError):
                await self.task
            self.task = None
        if notify:
            await self.socket.send_json({"type": "cancelled", **self._remote_result()})

    async def ask(self, query):
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 1600:
            raise ProviderError("Введите от 1 до 1600 символов.")
        async with self.lock:
            if self.display and await self.display.navigate(query):
                return
            await self._cancel(False)
            await self.socket.send_json({"type": "turn", "text": query.strip(), **self._remote_result()})
            self.task = asyncio.create_task(self._answer(query.strip()))

    async def _text(self, user):
        instructions = SYSTEM
        if self.display and await self.display.begin(user["content"]):
            instructions += (
                " Этот ответ появится на экране автоматически. Сразу дай запрошенное содержание. "
                "Если нужно, раздели его на строки. Не проси открыть окно и не запускай инструменты для показа."
            )
        messages = [{"role": "system", "content": instructions}, *self.history, user]
        request = AgentRequest([m.copy() for m in messages])
        completed = False
        try:
            async with aclosing(self.harness.stream(request)) as stream:
                async for event in stream:
                    if completed:
                        raise ProviderError("Провайдер прислал данные после завершения ответа.")
                    if isinstance(event, TurnCompleted):
                        completed = True
                    elif isinstance(event, TextDelta):
                        if event.text:
                            yield event.text
                    elif isinstance(event, ScreenCard):
                        if self.display:
                            await self.display.show(event)
                    elif type(event) in (ToolStarted, ToolCompleted, SubagentStarted, ApprovalRequired):
                        stage = type(event).stage
                        self.milestone(stage)
                        await self.socket.send_json({"type": "activity", "stage": stage})
                        if isinstance(event, ApprovalRequired):
                            raise ProviderError("Ассистент запросил разрешение. Подтверждение не отправлено.")
                    else:
                        raise ProviderError("Неизвестное событие ассистента.")
            if not completed:
                raise ProviderError("Ответ ассистента прерван.")
        finally:
            if not completed:
                try:
                    self._remote_status = await self.harness.cancel()
                except Exception:
                    self._remote_status = StopStatus.UNCONFIRMED

    async def _answer(self, query):
        send = self.socket.send_json
        start = time.monotonic()
        user = {"role": "user", "content": query}
        parts = []
        self.milestone("inspect")
        voice = self._pipeline = (
            SpeechPipeline(self.socket, self.speech, self._speech_settings, start) if self.speech else None
        )
        try:
            async with asyncio.timeout(150):
                async with aclosing(self._text(user)) as stream:
                    length = 0
                    async for delta in stream:
                        length += len(delta)
                        if length > 8000:
                            raise ProviderError("Слишком длинный ответ. Уточните вопрос.")
                        await send({"type": "delta", "text": delta, "ms": round((time.monotonic()-start)*1000)})
                        parts.append(delta)
                        if voice:
                            await voice.push(delta)
                answer = "".join(parts).strip()
                if not answer:
                    raise ProviderError("Провайдер вернул пустой ответ.")
                await send({"type": "text_done"})
                self.history.extend([user, {"role": "assistant", "content": answer}])
            if voice:
                await voice.finish()
            await send({"type": "done"})
            self.milestone("done")
        except asyncio.CancelledError:
            self.milestone("interrupted")
            raise
        except Exception as exc:
            self.milestone("blocked")
            message = str(exc) if isinstance(exc, ProviderError) else (
                "Истекло время ответа." if isinstance(exc, TimeoutError) else "Ошибка потока ответа.")
            with suppress(OSError, RuntimeError):
                await send({"type": "error", "message": message, **self._remote_result()})
        finally:
            if voice:
                await voice.close()
            self._pipeline = None
