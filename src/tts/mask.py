"""Contracts for real-time PCM and the offline voice laboratory."""
import abc
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any


class ISpeechProvider(abc.ABC):
    """Streaming synthesizer for a single conversation."""

    sample_rate: int

    def begin_turn(self) -> None:
        """Optionally start non-blocking warmup while the assistant generates text."""

    async def prepare(self, phrases: tuple[str, ...]) -> None:
        """Optionally cache fixed voice cues before the first conversation."""

    @abc.abstractmethod
    def stream(self, text: str) -> AsyncIterator[bytes]:
        """Yield mono signed 16-bit little-endian PCM for one spoken phrase."""


class IVoiceEngine(abc.ABC):
    """Backend for synthesis jobs, reference comparison and optional evaluation."""

    loaded: str | None = None

    @abc.abstractmethod
    def load(self, checkpoint: str) -> float:
        """Load a voice and return the elapsed time in seconds."""

    @abc.abstractmethod
    def synthesize(self, checkpoint: str, fragment: str, request: Any):
        """Synthesize one uninterrupted fragment."""

    @abc.abstractmethod
    def generate(self, checkpoint: str, text: str, output: Path, request: Any):
        """Render a complete job including pauses and timing metadata."""

    @abc.abstractmethod
    def analyze(self, audio: Path, text: str) -> dict:
        """Compare a rendered example with the requested transcript."""

    @abc.abstractmethod
    def close(self) -> None:
        """Release models and any processes owned by the engine."""
