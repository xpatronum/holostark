"""One optional introduction per turn, independent of the answer and speech backend."""
import asyncio
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass
from functools import partial
import random
import re
from typing import Protocol

from src.llm.mask import ILLMProvider
from .config import SpeechSettings

_MAX_CHARS = 72
_PREFIX = "VOICE: "


@dataclass(frozen=True)
class CuePlan:
    """The speech pipeline owns scheduling, cancellation and playback."""

    prompt: str | None = None
    generate: Callable[[], Awaitable[str | None]] | None = None
    use_fixed: bool = False


class IVoiceCueProvider(Protocol):
    def plan(self, query: str, style: str | None) -> CuePlan:
        """Return immediately. A missing style means silence for generated cues."""
        ...


class DisabledVoiceCues:
    def plan(self, query: str, style: str | None) -> CuePlan:
        return CuePlan()


class SameTurnVoiceCues:
    def __init__(self, *, contextual: bool):
        self.contextual = contextual

    def plan(self, query: str, style: str | None) -> CuePlan:
        if self.contextual:
            return CuePlan(prompt=style)
        # Keep explicitly configured phrases for legacy setups and unsupported harnesses.
        return CuePlan(use_fixed=True)


class ParallelVoiceCues:
    """Send only the current utterance to a separate, tool-free text model."""

    def __init__(self, model: ILLMProvider, instruction: str, timeout: float):
        self.model = model
        self.instruction = instruction
        self.timeout = timeout

    def plan(self, query: str, style: str | None) -> CuePlan:
        if not style:
            return CuePlan()
        return CuePlan(generate=partial(self._generate, query, style))

    async def _generate(self, query: str, style: str) -> str | None:
        instruction = (
            f"{self.instruction}\n{style}\n"
            f"Начни реплику с метки «{_PREFIX}». Для простых или чувствительных запросов верни только 0."
        )
        messages = [{"role": "system", "content": instruction},
                    {"role": "user", "content": query}]
        text = ""
        async with asyncio.timeout(self.timeout), aclosing(self.model.stream(messages)) as stream:
            async for delta in stream:
                text += delta
                if len(text) > _MAX_CHARS + len(_PREFIX):
                    return None
        return text.removeprefix(_PREFIX).strip() if text.startswith(_PREFIX) else None


class VoiceCues:
    """Choose one style per turn. Only remember the last audible cue in this dialogue."""

    def __init__(self, provider: IVoiceCueProvider, settings: SpeechSettings):
        self.provider = provider
        self.settings = settings
        self.last: str | None = None

    def plan(self, query: str) -> CuePlan:
        weights = self.settings.model_cues
        prompt = None
        if weights:
            style = random.choices(list(weights), weights=list(weights.values()))[0]
            if style != "silence":
                prompt = getattr(self.settings.cue_prompts, style)
        return self.provider.plan(query, prompt)

    def accepts(self, text: str) -> bool:
        # A plain spoken line only. Reject links, markup, numbers and multi-line content.
        return (isinstance(text, str) and 1 <= len(text) <= _MAX_CHARS and text[0].isalpha()
                and len(text.split()) <= 7 and text != self.last
                and all(c.isalpha() or c in " ,.!…—-’'" for c in text)
                and not re.search(r"\w\.\w", text))
