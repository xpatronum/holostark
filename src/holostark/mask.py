"""Interfaces between the dialogue, plugins and application adapters."""
import abc
from collections.abc import Callable
from typing import Protocol

from src.asr.mask import IWakeDetector
from src.asr.mask import IRecognitionProvider
from src.harness.mask import IAgentHarness
from src.llm.mask import ILLMProvider
from src.tts.mask import ISpeechProvider

Provider = IRecognitionProvider | IWakeDetector | ILLMProvider | IAgentHarness | ISpeechProvider


class IRegistry(abc.ABC):
    @abc.abstractmethod
    def add(self, kind: str, key: str, label: str, factory: Callable[[], Provider]) -> None:
        """Register a factory without initializing models or network connections."""

    @abc.abstractmethod
    def create(self, kind: str, key: str | None = None) -> Provider:
        """Build by registered ID. Omission selects the first provider of this kind."""

    @abc.abstractmethod
    def describe(self) -> dict[str, dict[str, str]]:
        """Return display labels indexed by kind and provider identifier."""


class IOutput(Protocol):
    """Output used by the dialogue. A Starlette WebSocket implements both methods."""

    async def send_json(self, data: dict) -> None: ...
    async def send_bytes(self, data: bytes) -> None: ...


class IEventSink(Protocol):
    def __call__(self, stage: str) -> None:
        """Publish a bounded lifecycle event without recording conversation data."""
        ...
