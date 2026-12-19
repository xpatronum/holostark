"""One private conversation per socket, with independent token and PCM streams."""
import asyncio
from collections import deque
from contextlib import aclosing, suppress
import re
import time
import logging

from src.harness.mask import (
    AgentRequest, ApprovalRequired, IAgentHarness, StopStatus, SubagentStarted, TextDelta,
    ToolCompleted, ToolStarted, TurnCompleted,
)
from src.tts.mask import ISpeechProvider
from .errors import ProviderError
from .mask import IEventSink, IOutput

log = logging.getLogger(__name__)

SYSTEM = (
    "Ты Джарвис, голосовой ассистент HoloStark. Отвечай естественно, на языке "
    "собеседника, по умолчанию по-русски. Начинай с короткой законченной фразы. "
    "Обычно достаточно одного-трёх предложений. Пиши для произнесения вслух. "
    "Не используй разметку и служебные теги. Не выдумывай результаты действий."
)


class Phrases:
    """Incremental sentence boundaries and a bounded fallback for unpunctuated text."""

    def __init__(self):
        self.pending = ""
        self.code = False

    def _clean(self, text):
        spoken = []
        for i, part in enumerate(text.split("```")):
            if i:
                self.code = not self.code
            if not self.code:
                spoken.append(part)
        text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", " ".join(spoken))
        text = re.sub(r"https?://\S+|\[[^\]]*\]|[*_`#<>|~]", " ", text)
        return re.sub(r"\s+([,.!?…])", r"\1", " ".join(text.split())) if re.search(r"\w", text) else ""

    def push(self, delta, final=False):
        self.pending += delta
        while self.pending:
            match = re.search(r'[.!?…]+[»”"]*(?=\s|$)|\n', self.pending)
            if match and match.end() <= 180:
                end = match.end()
            elif len(self.pending) > 180:
                end = self.pending.rfind(" ", 60, 180)
                if end < 0:
                    end = 180
            elif final:
                end = len(self.pending)
            else:
                break
            phrase = self._clean(self.pending[:end])
            self.pending = self.pending[end:].lstrip()
            if phrase:
                yield phrase


class Conversation:
    def __init__(self, socket: IOutput, harness: IAgentHarness, speech: ISpeechProvider | None,
                 milestone: IEventSink, history_turns: int = 6):
        self.socket, self.harness, self.speech = socket, harness, speech
        self.history = deque(maxlen=history_turns * 2)
        self._events = milestone
        self._remote_status: StopStatus | None = None
        self.task = None
        self.lock = asyncio.Lock()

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
            await self._cancel(False)
            await self.socket.send_json({"type": "turn", "text": query.strip(), **self._remote_result()})
            self.task = asyncio.create_task(self._answer(query.strip()))

    async def _text(self, user):
        messages = [{"role": "system", "content": SYSTEM}, *self.history, user]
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
        queue = asyncio.Queue(maxsize=24)
        parts = []
        phrases = Phrases()
        self.milestone("inspect")
        worker = asyncio.create_task(self._speak(queue, start)) if self.speech else None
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
                        if worker:
                            for phrase in phrases.push(delta):
                                await queue.put(phrase)
                answer = "".join(parts).strip()
                if not answer:
                    raise ProviderError("Провайдер вернул пустой ответ.")
                await send({"type": "text_done"})
                if worker:
                    for phrase in phrases.push("", final=True):
                        await queue.put(phrase)
                    await queue.put(None)
                    await worker
                await send({"type": "done"})
                self.history.extend([user, {"role": "assistant", "content": answer}])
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
            if worker and not worker.done():
                worker.cancel()
            if worker:
                await asyncio.gather(worker, return_exceptions=True)

    async def _speak(self, queue, start):
        # A TTS failure should leave the text channel and its backpressure intact.
        failed = started = False
        while (phrase := await queue.get()) is not None:
            if failed:
                continue
            try:
                async with aclosing(self.speech.stream(phrase)) as stream:
                    async for block in stream:
                        if not block or len(block) % 2:
                            raise ProviderError("Проверьте формат PCM16.")
                        if not started:
                            await self.socket.send_json({"type": "audio", "rate": self.speech.sample_rate,
                                                         "ms": round((time.monotonic()-start)*1000)})
                            started = True
                        await self.socket.send_bytes(block)
            except Exception as exc:
                failed = True
                message = str(exc) if isinstance(exc, ProviderError) else "Ошибка синтеза речи."
                await self.socket.send_json({"type": "speech_error", "message": message})
