"""One bounded, cancellable speech stream per answer."""
import asyncio
from contextlib import aclosing
import re
import time

from src.tts.mask import ISpeechProvider
from .config import SpeechSettings
from .errors import ProviderError
from .mask import IOutput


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


class SpeechPipeline:
    """The producer never waits for synthesis. Stop the voice if it falls behind."""

    def __init__(self, output: IOutput, provider: ISpeechProvider, settings: SpeechSettings, start: float):
        self.output = output
        self.provider = provider
        self.settings = settings
        self.start = start
        self.phrases = Phrases()
        # One reserved slot for the terminator, even if the phrase budget is used up.
        self.queue: asyncio.Queue[str | None] = asyncio.Queue(settings.queue_size + 1)
        self.started = self.failed = False
        self.worker = asyncio.create_task(self._play())

    def cancel(self):
        if not self.worker.done() and not self.worker.cancelling():
            self.worker.cancel()

    async def close(self):
        self.cancel()
        await asyncio.gather(self.worker, return_exceptions=True)

    async def _fail(self, message: str):
        if not self.failed:
            self.failed = True
            await self.output.send_json({"type": "speech_error", "message": message})

    async def push(self, delta: str, *, final=False):
        if self.failed:
            return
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
            while (phrase := await self.queue.get()) is not None:
                await self._synthesize(phrase)
        except TimeoutError:
            await self._fail("Синтезатор не прислал звук вовремя.")
        except ProviderError as exc:
            await self._fail(str(exc))
        except Exception:
            await self._fail("Ошибка синтеза речи.")

    async def _synthesize(self, phrase: str):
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
                first = False
                if not self.started:
                    elapsed = round((time.monotonic() - self.start) * 1000)
                    await self.output.send_json({"type": "audio", "rate": self.provider.sample_rate, "ms": elapsed})
                    self.started = True
                await self.output.send_bytes(block)
