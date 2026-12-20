"""One silent local speech warmup per console, shared by all connections."""
import asyncio
from contextlib import aclosing
import logging
import os
import re
import time

from src.tts.mask import ISpeechProvider
from src.tts.streaming import Drama3Provider
from .errors import ProviderError

log = logging.getLogger("uvicorn.error")


def _local(voice: ISpeechProvider | None) -> bool:
    # Plugin IDs can be reused by an injected registry. Only the built-in
    # provider on the native loopback endpoint can synthesize automatically.
    return (type(voice) is Drama3Provider and voice.model == "drama-3"
            and bool(re.fullmatch(r"http://(?:127\.0\.0\.1|localhost|\[::1\]):[0-9]+/v1/?", voice.base_url)))


class VoiceWarmup:
    retry_delays = (0, 1, 3, 7)
    ttl = 540  # Native audio.cpp unloads idle models after ten minutes.

    def __init__(self):
        self.enabled = os.getenv("HOLOSTARK_AUTO_WARMUP", "").lower() not in ("off", "false", "0")
        self.task: asyncio.Task | None = None
        self.manual = False
        self.playing = 0
        self.ready_until = 0.

    @property
    def busy(self):
        return self.manual or (self.task is not None and not self.task.done())

    @property
    def status(self):
        if self.busy:
            return "warming"
        return "ready" if time.monotonic() < self.ready_until else "idle"

    def start(self, voice: ISpeechProvider | None) -> str | None:
        if not self.enabled or not _local(voice):
            return None
        if not self.busy and not self.playing and time.monotonic() >= self.ready_until:
            self.task = asyncio.create_task(self._background(voice))
        return self.status

    async def _background(self, voice: Drama3Provider):
        try:
            async with asyncio.timeout(90):
                for attempt, delay in enumerate(self.retry_delays, 1):
                    if delay:
                        await asyncio.sleep(delay)
                    try:
                        await self._render(voice, "Готов.")
                        return
                    except ProviderError:
                        # The TTS service may be starting alongside the console.
                        if attempt == len(self.retry_delays):
                            raise
        except Exception as exc:
            log.debug("Local speech warmup failed (%s)", type(exc).__name__)

    async def _render(self, voice: ISpeechProvider, text: str):
        async for _ in voice.stream(text):
            pass
        self.prepared(voice)

    async def run(self, voice: ISpeechProvider):
        """Explicit user request, including third-party providers."""
        self.manual = True
        try:
            async with asyncio.timeout(90):
                await self._render(voice, "Готов к работе, сэр.")
        finally:
            self.manual = False

    async def close(self):
        """Stop the background task on shutdown or when real speech arrives."""
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def prepared(self, voice: ISpeechProvider) -> None:
        if _local(voice):
            self.ready_until = time.monotonic() + self.ttl

    def for_playback(self, voice: ISpeechProvider | None) -> ISpeechProvider | None:
        if self.enabled and _local(voice):
            return _Playback(voice, self)
        return voice


class _Playback(ISpeechProvider):
    """Foreground synthesis preempts any background work on the same server."""

    def __init__(self, voice, warmup):
        self.voice, self.warmup = voice, warmup
        self.sample_rate = voice.sample_rate

    def begin_turn(self):
        self.warmup.start(self.voice)

    async def stream(self, text):
        self.warmup.playing += 1
        try:
            await self.warmup.close()
            async with aclosing(self.voice.stream(text)) as stream:
                async for block in stream:
                    yield block
            self.warmup.prepared(self.voice)
        finally:
            self.warmup.playing -= 1
