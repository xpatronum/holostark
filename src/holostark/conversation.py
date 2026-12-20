"""One private conversation per socket, with independent token and PCM streams."""
import asyncio
from collections import deque
from contextlib import aclosing, suppress
from enum import Enum, auto
import logging
import secrets
import time

from src.asr.live_signal import interruption_kind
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
    "Не используй разметку и служебные теги. Не выдумывай результаты действий. "
    "Обращение «сэр» и сообщения о ходе работы произносит сама консоль. "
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
        return {"stop": cls.STOP, "pause": cls.PAUSE}.get(interruption_kind(command), cls.ASK)


class DialogueWindow:
    """Only accepted voice turns can open a window on this connection."""

    def __init__(self, seconds: int, clock=None):
        self.seconds = seconds
        self._clock = clock or time.monotonic
        self._opened = 0.0
        self.ticket = self.pending = None
        self._deadline = 0.0
        self.generation = 0

    @property
    def active(self) -> bool:
        return self._clock() < self._deadline

    def at(self, received_at: float) -> str | None:
        """A sentence retains its eligibility from the first voiced frame."""
        if self._opened <= received_at < self._deadline:
            return self.ticket
        return None

    def renew(self) -> int:
        self.ticket = secrets.token_urlsafe(16)
        self._opened = self._clock()
        self._deadline = self._opened + self.seconds
        return self.seconds

    def close(self) -> None:
        # Invalidate recognition and responses in flight when muted or reset.
        self.generation += 1
        self.ticket = self.pending = None
        self._deadline = 0.0


class Conversation:
    def __init__(self, socket: IOutput, harness: IAgentHarness, speech: ISpeechProvider | None,
                 milestone: IEventSink, history_turns: int = 6, *, speech_settings: SpeechSettings | None = None,
                 follow_up_seconds: int = 0, playback_ack: bool = False):
        self.socket, self.harness, self.speech = socket, harness, speech
        self.window = DialogueWindow(follow_up_seconds)
        self.playback_ack = playback_ack
        self._turn_id = None
        self._started_at = 0.
        self._playing = False
        self._speech_settings = speech_settings or SpeechSettings()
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
        return self._playing or (self.task is not None and not self.task.done())

    def owns_turn(self, turn_id: str) -> bool:
        return self._turn_id is not None and self._turn_id == turn_id

    def set_speech(self, speech: ISpeechProvider | None) -> None:
        if self.busy:
            raise ProviderError("Дождитесь завершения ответа.")
        self.speech = speech

    def interruptible_at(self, received_at: float) -> str | None:
        if received_at >= self._started_at and self.busy:
            return self._turn_id
        return None

    def played(self, playback_id) -> bool:
        """Acknowledge this turn once. Only voice requests may open a window."""
        if not self.playback_ack or not self.owns_turn(playback_id):
            return False
        self._playing = False
        if playback_id != self.window.pending:
            return False
        self.window.pending = None
        self.window.renew()
        return True

    async def cancel(self, notify=True, *, keep_listening=False, turn_id=None):
        async with self.lock:
            if turn_id is not None and not self.owns_turn(turn_id):
                return
            self.window.close()
            if keep_listening:
                self.window.renew()
            await self._cancel(notify)

    async def reset(self):
        self.window.close()
        async with self.lock:
            await self._cancel(True)
            self.history.clear()
            self._opened = False

    async def close(self):
        self.window.close()
        async with self.lock:
            await self._cancel(False, disconnect=True)
            self.history.clear()
            await self.harness.close()

    async def _cancel(self, notify, *, disconnect=False):
        flush = not disconnect and self.playback_ack and (self._playing or self._pipeline is not None)
        self._turn_id = None
        self._playing = False
        if self.task:
            if self._pipeline:
                self._pipeline.cancel()
            self.task.cancel()
            try:
                # The UI must stop queued audio before remote cleanup finishes.
                if flush:
                    await self.socket.send_json({"type": "interrupt"})
            finally:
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
            # A shortcut consumes the same listening window as a question,
            # even if display navigation returns without creating a turn.
            if self.playback_ack:
                self.window.close()
            if not acknowledge and self.display:
                view = await self.display.navigate(query)
                if view:
                    if view == "backlog":
                        await self._cancel(True)
                    return
            generation = self.window.generation if spoken else None
            await self._cancel(False)
            self._turn_id = secrets.token_urlsafe(16)
            self._started_at = time.monotonic()
            if self.speech:
                with suppress(Exception):
                    self.speech.begin_turn()
            turn = {"type": "turn", "text": query.strip(), **self._remote_result()}
            if acknowledge:
                turn["acknowledge"] = True
            await self.socket.send_json(turn)
            self.task = asyncio.create_task(self._answer(query.strip(), generation, acknowledge))

    async def _text(self, user, acknowledge, voice: SpeechPipeline | None):
        first = not self._opened
        self._opened = True
        settings = self._speech_settings
        if acknowledge:
            yield settings.wake_reply if first else settings.repeat_wake_reply
            return
        if voice:
            voice.wait_for_answer()
        instructions = SYSTEM
        if self.display and await self.display.begin(user["content"]):
            instructions += (
                " Этот ответ появится на экране автоматически. Сразу дай запрошенное содержание. "
                "Если нужно, раздели его на строки. Не проси открыть окно. Для показа не нужны дополнительные действия."
            )
        messages = [{"role": "system", "content": instructions}, *self.history, user]
        request = AgentRequest([m.copy() for m in messages])
        completed = False
        try:
            async with aclosing(self.harness.stream(request)) as stream:
                async for event in stream:
                    if asyncio.current_task().cancelling():
                        raise asyncio.CancelledError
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
                        activity = {"type": "activity", "stage": stage}
                        if isinstance(event, ToolStarted) and event.tool in ("web", "board"):
                            activity["tool"] = event.tool
                            if voice:
                                voice.cue(settings.web_reply if event.tool == "web" else settings.board_reply)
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
            SpeechPipeline(self.socket, self.speech, self._speech_settings, start) if self.speech else None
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
            if self.playback_ack:
                self._playing = bool(voice and voice.audible)
                if generation == self.window.generation and self.window.seconds:
                    self.window.pending = self._turn_id
                if self._playing or self.window.pending:
                    done["playback_id"] = self._turn_id
            elif generation == self.window.generation:
                done["follow_up_seconds"] = self.window.renew()
            await send(done)
            self.milestone("done")
        except asyncio.CancelledError:
            self.milestone("interrupted")
            raise
        except Exception as exc:
            if asyncio.current_task().cancelling():
                self.milestone("interrupted")
                raise asyncio.CancelledError from exc
            self.milestone("blocked")
            message = str(exc) if isinstance(exc, ProviderError) else (
                "Истекло время ответа." if isinstance(exc, TimeoutError) else "Ошибка потока ответа.")
            with suppress(OSError, RuntimeError):
                await send({"type": "error", "message": message, **self._remote_result()})
        finally:
            if voice:
                await voice.close()
            self._pipeline = None
