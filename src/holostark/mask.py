"""Interfaces between the dialogue, plugins and application adapters."""
import abc
from collections.abc import Callable
from typing import ClassVar, Protocol

from holostark.stt import IRecognitionProvider, ISpeakerEncoder, IWakeDetector
from holostark.tts import ISpeechProvider
from src.harness.mask import IAgentHarness, ScreenCard, ScreenReport
from src.llm.mask import ILLMProvider

Provider = IRecognitionProvider | ISpeakerEncoder | IWakeDetector | ILLMProvider | IAgentHarness | ISpeechProvider


class IRegistry(abc.ABC):
    @abc.abstractmethod
    def add(self, kind: str, key: str, label: str, factory: Callable[[], Provider]) -> None:
        """Register a factory without initializing models or network connections."""

    @abc.abstractmethod
    def create(self, kind: str, key: str | None = None) -> Provider:
        """Build by registered ID. Omission selects the first provider of this kind."""

    def default_speech(self) -> str:
        """Initial browser selection, independent of microphone availability."""
        return next(iter(self.describe().get("speech", {})), "off")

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


class IDisplay(Protocol):
    """Per-connection companion to the spoken dialogue."""

    shortcuts: ClassVar[dict[str, str]]

    def __init__(self, output: IOutput): ...

    async def navigate(self, text: str) -> str | None:
        """Return the requested view when navigation handled the command."""
        ...

    async def begin(self, text: str) -> bool:
        """Return whether the user asked to present this turn on screen."""
        ...

    async def show(self, card: ScreenCard | ScreenReport) -> None:
        """Present a dedicated visual result from the harness."""
        ...
