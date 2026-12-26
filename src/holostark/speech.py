"""One bounded, cancellable speech stream per answer."""
import asyncio
from contextlib import aclosing
import logging
import random
import re
import time

from src.tts.mask import ISpeechProvider
from .config import SpeechSettings
from .errors import ProviderError
from .mask import IOutput

log = logging.getLogger(__name__)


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
            # The next delta can turn "3." into "3.14".
            if not final and len(self.pending) <= 180 and match and match.end() == len(self.pending):
                if re.search(r"\d\.$", self.pending):
                    break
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


class VoiceCues:
    """Choose a style per turn and remember only the last audible cue in this dialogue."""

    def __init__(self):
        self.last: str | None = None

    def prompt(self, settings: SpeechSettings) -> str | None:
        weights = settings.model_cues
        if not weights:
            return None
        style = random.choices(list(weights), weights=list(weights.values()))[0]
        return None if style == "silence" else getattr(settings.cue_prompts, style)

    def accepts(self, text: str) -> bool:
        # A plain spoken line only. Reject links, markup, numbers and multi-line content.
        return (isinstance(text, str) and 1 <= len(text) <= 72 and text[0].isalpha()
                and len(text.split()) <= 7 and text != self.last
                and all(c.isalpha() or c in " ,.!…—-’'" for c in text)
                and not re.search(r"\w\.\w", text))


class SpeechPipeline:
    """The producer never waits for synthesis. Stop the voice if it falls behind."""

    def __init__(self, output: IOutput, provider: ISpeechProvider, settings: SpeechSettings, start: float,
                 cues: VoiceCues):
        self.output = output
        self.provider = provider
        self.settings = settings
        self.start = start
        self._cues = cues
        self._contextual = False
        self._expect_cue = False
        self._pending: str | None = None
        self.phrases = Phrases()
        # One reserved slot for the terminator, even if the phrase budget is used up.
        self.queue: asyncio.Queue[str | None] = asyncio.Queue(settings.queue_size + 1)
        self.started = self.failed = False
        self._timer: asyncio.TimerHandle | None = None
        self._cue: asyncio.Task | None = None
        self._answering = False
        self._cue_audible = False
        self.worker = asyncio.create_task(self._play())

    def wait_for_answer(self, *, supports_voice_cues: bool) -> str | None:
        self._contextual = supports_voice_cues and self.settings.model_cues is not None
        if self._contextual:
            prompt = self._cues.prompt(self.settings)
            self._expect_cue = prompt is not None
            return prompt
        if self.settings.waiting_reply:
            self._schedule(self.settings.waiting_reply)
        return None

    def model_cue(self, text: str):
        if not self._expect_cue or self._answering:
            return
        self._expect_cue = False
        if self._cues.accepts(text):
            self._pending = text
            self._schedule(text)

    def _schedule(self, text: str):
        delay = max(0, self.start + self.settings.waiting_delay - time.monotonic())
        self._timer = asyncio.get_running_loop().call_later(delay, self._cue_once, text)

    def tool_started(self, tool: str):
        self._expect_cue = False
        if self._contextual:
            self._cue_once(self._pending)
        elif tool in ("web", "board"):
            self._cue_once(self.settings.web_reply if tool == "web" else self.settings.board_reply)

    def _cue_once(self, phrase: str | None):
        """Speak at most one progress cue, never the tool's input or output."""
        if self._timer:
            self._timer.cancel()
        if phrase and not self._answering and self._cue is None:
            self._cue = asyncio.create_task(self._play_cue(phrase))

    async def _play_cue(self, phrase: str):
        try:
            async with asyncio.timeout(self.settings.cue_timeout):
                await self._synthesize(phrase, cue=True)
        except Exception as exc:
            # An optional cue must not disable synthesis of the actual answer.
            log.debug("Speech cue unavailable (%s)", type(exc).__name__)

    def cancel(self):
        if self._timer:
            self._timer.cancel()
        for task in (self.worker, self._cue):
            if task and not task.done() and not task.cancelling():
                task.cancel()

    async def close(self):
        self.cancel()
        await asyncio.gather(*(t for t in (self.worker, self._cue) if t), return_exceptions=True)

    async def _fail(self, message: str):
        if not self.failed:
            self.failed = True
            await self.output.send_json({"type": "speech_error", "message": message})

    async def push(self, delta: str, *, final=False):
        if self.failed:
            return
        if not self._answering and (delta.strip() or final):
            self._answering = True
            if self._timer:
                self._timer.cancel()
            if self._cue and not self._cue_audible:
                self._cue.cancel()
        for phrase in self.phrases.push(delta, final):
            if self.queue.qsize() >= self.settings.queue_size:
                self.cancel()
                await self._fail("Озвучка не успевает за ответом. Продолжаю текстом.")
                return
            self.queue.put_nowait(phrase)

    async def finish(self):
        await self.push("", final=True)
        if self.failed:
            return
        self.queue.put_nowait(None)
        try:
            async with asyncio.timeout(self.settings.drain_timeout):
                await asyncio.shield(self.worker)
        except TimeoutError:
            self.cancel()
            await self._fail("Истекло время озвучки ответа.")

    async def _play(self):
        try:
            phrase = await self.queue.get()
            # Keep a single consumer of the provider, even during cancellation cleanup.
            if self._cue:
                await asyncio.gather(self._cue, return_exceptions=True)
            while phrase is not None:
                await self._synthesize(phrase)
                phrase = await self.queue.get()
        except TimeoutError:
            await self._fail("Синтезатор не прислал звук вовремя.")
        except ProviderError as exc:
            await self._fail(str(exc))
        except Exception:
            await self._fail("Ошибка синтеза речи.")

    async def _synthesize(self, phrase: str, *, cue=False):
        async with aclosing(self.provider.stream(phrase)) as stream:
            first = True
            while True:
                timeout = self.settings.first_timeout if first else self.settings.chunk_timeout
                try:
                    async with asyncio.timeout(timeout):
                        block = await anext(stream)
                except StopAsyncIteration:
                    if first:
                        raise ProviderError("Синтезатор вернул пустой ответ.") from None
                    return
                if not block or len(block) % 2:
                    raise ProviderError("Проверьте формат PCM16.")
                if cue and first:
                    self._cue_audible = True
                    await self.output.send_json({"type": "audio", "rate": self.provider.sample_rate, "cue": True})
                elif not cue and not self.started:
                    elapsed = round((time.monotonic() - self.start) * 1000)
                    await self.output.send_json({"type": "audio", "rate": self.provider.sample_rate, "ms": elapsed})
                    self.started = True
                await self.output.send_bytes(block)
                if cue and first:
                    self._cues.last = phrase
                first = False
