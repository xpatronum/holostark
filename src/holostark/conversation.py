"""One private conversation per socket, with independent token and PCM streams."""
import asyncio
from collections import deque
from contextlib import aclosing, suppress
from enum import Enum, auto
import time
import logging

from src.harness.mask import (
    AgentRequest, ApprovalRequired, IAgentHarness, StopStatus, SubagentStarted, TextDelta,
    ToolCompleted, ToolStarted, TurnCompleted, VoiceCue,
    ScreenCard, ScreenReport,
)
from holostark.tts import ISpeechProvider
from .config import SpeechSettings
from .cues import IVoiceCueProvider, VoiceCues
from .registry import build_voice_cue_provider
from .speech import Phrases as Phrases, SpeechPipeline
from .errors import ProviderError
from .mask import IDisplay, IEventSink, IOutput

log = logging.getLogger(__name__)

SYSTEM = (
    "Ты Джарвис, голосовой ассистент HoloStark. Отвечай естественно, на языке "
    "собеседника, по умолчанию по-русски. Начинай с короткой законченной фразы. "
    "Обычно достаточно одного-трёх предложений. Пиши для произнесения вслух. "
    "Не используй разметку и служебные теги. Не выдумывай результаты действий. "
    "Обращение «сэр» произносит сама консоль. "
    "В ответе обойдись без обращений, обещаний поискать и комментариев о прерывании. "
    "Сразу отвечай на последний вопрос."
)


class VoiceAction(Enum):
    ASK = auto()
    WAKE = auto()
    PAUSE = auto()
    STOP = auto()

    @classmethod
    def classify(cls, command: list[str], *, active: bool):
        """Only complete, verified utterances are eligible for local interruption."""
        if not command:
            return cls.PAUSE if active else cls.WAKE
        phrase = " ".join(command).removeprefix("пожалуйста ").removesuffix(" пожалуйста")
        if phrase in {"стоп", "замолчи", "отмена", "stop"}:
            return cls.STOP
        if phrase in {"остановись", "останови", "подожди", "погоди", "хватит", "пауза", "стой",
                      "прервись", "не продолжай", "помолчи", "прекрати", "хватит говорить",
                      "так стоп", "все стоп", "стоп джарвис"} or set(command) == {"стоп"}:
            return cls.PAUSE
        return cls.ASK


class DialogueWindow:
    """Only verified voice turns can open a window on this connection."""

    def __init__(self, seconds: int, clock=time.monotonic):
        self.seconds = seconds
        self._clock = clock
        self._deadline = 0.0
        self.generation = 0

    @property
    def active(self) -> bool:
        return self._clock() < self._deadline

    def renew(self) -> int:
        self._deadline = self._clock() + self.seconds
        return self.seconds

    def close(self) -> None:
        # Invalidate recognition and responses in flight when muted or reset.
        self.generation += 1
        self._deadline = 0.0


class Conversation:
    def __init__(self, socket: IOutput, harness: IAgentHarness, speech: ISpeechProvider | None,
                 milestone: IEventSink, history_turns: int = 6, *, speech_settings: SpeechSettings | None = None,
                 follow_up_seconds: int = 0, cue_provider: IVoiceCueProvider | None = None):
        self.socket, self.harness, self.speech = socket, harness, speech
        self.window = DialogueWindow(follow_up_seconds)
        self._speech_settings = speech_settings or SpeechSettings()
        if cue_provider is None:
            cue_provider = build_voice_cue_provider(self._speech_settings, harness)
        self._cues = VoiceCues(cue_provider, self._speech_settings)
        self._opened = False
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

    async def cancel(self, notify=True, *, keep_listening=False):
        self.window.close()
        async with self.lock:
            if keep_listening:
                self.window.renew()
            await self._cancel(notify)

    async def reset(self):
        self.window.close()
        async with self.lock:
            await self._cancel(True)
            self.history.clear()
            self.harness.reset()
            self._cues.last = None
            self._opened = False

    async def close(self):
        self.window.close()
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
            event = {"type": "cancelled", **self._remote_result()}
            if self.window.active:
                event["follow_up_seconds"] = self.window.seconds
            await self.socket.send_json(event)

    async def ask(self, query, *, spoken=False, acknowledge=False):
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 1600:
            raise ProviderError("Введите от 1 до 1600 символов.")
        async with self.lock:
            if not acknowledge and self.display:
                view = await self.display.navigate(query)
                if view:
                    if view == "backlog":
                        await self._cancel(True)
                    return
            await self._cancel(False)
            turn = {"type": "turn", "text": query.strip(), **self._remote_result()}
            if acknowledge:
                turn["acknowledge"] = True
            await self.socket.send_json(turn)
            generation = self.window.generation if spoken else None
            self.task = asyncio.create_task(self._answer(query.strip(), generation, acknowledge))

    async def _text(self, user, acknowledge, voice: SpeechPipeline | None):
        first = not self._opened
        self._opened = True
        settings = self._speech_settings
        if acknowledge:
            yield settings.wake_reply if first else settings.repeat_wake_reply
            return
        cue_prompt = voice.wait_for_answer(user["content"]) if voice else None
        instructions = SYSTEM
        if self.display and await self.display.begin(user["content"]):
            instructions += (
                " Этот ответ появится на экране автоматически. Сразу дай запрошенное содержание. "
                "Если нужно, раздели его на строки. Не проси открыть окно. Для показа не нужны дополнительные действия."
            )
        messages = [{"role": "system", "content": instructions}, *self.history, user]
        request = AgentRequest([m.copy() for m in messages], cue_prompt=cue_prompt)
        completed = False
        try:
            async with aclosing(self.harness.stream(request)) as stream:
                async for event in stream:
                    if completed:
                        raise ProviderError("Провайдер прислал данные после завершения ответа.")
                    if isinstance(event, TurnCompleted):
                        completed = True
                    elif isinstance(event, VoiceCue):
                        if voice:
                            voice.model_cue(event.text)
                    elif isinstance(event, TextDelta):
                        if event.text:
                            yield event.text
                    elif isinstance(event, (ScreenCard, ScreenReport)):
                        if self.display:
                            await self.display.show(event)
                    elif type(event) in (ToolStarted, ToolCompleted, SubagentStarted, ApprovalRequired):
                        stage = type(event).stage
                        self.milestone(stage)
                        activity = {"type": "activity", "stage": stage}
                        if isinstance(event, ToolStarted) and event.tool in ("web", "board", "python", "agents"):
                            activity["tool"] = event.tool
                            if voice:
                                voice.tool_started(event.tool)
                        if isinstance(event, SubagentStarted) and event.run:
                            activity.update(run=event.run, title=event.title)
                        await self.socket.send_json(activity)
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

    async def _answer(self, query, generation, acknowledge):
        send = self.socket.send_json
        start = time.monotonic()
        user = {"role": "user", "content": query}
        parts = []
        self.milestone("inspect")
        voice = self._pipeline = (
            SpeechPipeline(self.socket, self.speech, self._speech_settings, start, self._cues)
            if self.speech else None
        )
        try:
            async with asyncio.timeout(150):
                async with aclosing(self._text(user, acknowledge, voice)) as stream:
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
                if not acknowledge:
                    self.history.extend([user, {"role": "assistant", "content": answer}])
            if voice:
                await voice.finish()
            done = {"type": "done"}
            if generation == self.window.generation:
                done["follow_up_seconds"] = self.window.renew()
            await send(done)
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
