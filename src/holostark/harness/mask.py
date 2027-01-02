"""Typed events for a single turn. Only TextDelta contributes to the answer."""
import abc
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar

from ..errors import ProviderError


@dataclass(frozen=True)
class AgentRequest:
    """A fresh snapshot with system instructions, completed exchanges and the new query."""

    messages: list[dict[str, str]]
    cue_prompt: str | None = None
    spoken: bool = True


class AgentEvent:
    """An event from an agent runtime."""


@dataclass(frozen=True)
class TextDelta(AgentEvent):
    text: str


@dataclass(frozen=True)
class VoiceCue(AgentEvent):
    """One optional, user-facing spoken line outside the answer and history."""

    text: str


@dataclass(frozen=True)
class ScreenCard(AgentEvent):
    """Plain text for the current screen, independent of the spoken reply."""

    title: str
    text: str

    def __post_init__(self):
        for value, limit in ((self.title, 120), (self.text, 8000)):
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError("Invalid screen content")


@dataclass(frozen=True)
class ScreenReport(AgentEvent):
    """Computed locally by a tool adapter, separate from generated text."""

    report: dict


class Activity(AgentEvent):
    stage: ClassVar[str]


@dataclass(frozen=True)
class ToolStarted(Activity):
    stage = "tool_started"
    tool: str = ""


class ToolCompleted(Activity):
    stage = "tool_completed"


@dataclass(frozen=True)
class SubagentStarted(Activity):
    run: str = ""
    title: str = ""
    stage = "subagent_started"


class ApprovalRequired(Activity):
    stage = "approval_required"


class TurnCompleted(AgentEvent):
    """Terminal success. An interrupted or failed stream never emits this event."""


class StopStatus(StrEnum):
    """Last observed remote outcome, independent of local audio cancellation."""

    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    FAILED = "failed"
    UNCONFIRMED = "unconfirmed"


class IAgentHarness(abc.ABC):
    """One harness per connection. Release per-turn resources when the stream closes."""

    supports_voice_cues: ClassVar[bool] = False

    @abc.abstractmethod
    def stream(self, request: AgentRequest) -> AsyncIterator[AgentEvent]:
        """End with TurnCompleted or raise ProviderError with a safe message."""

    async def collect(self, request: AgentRequest) -> str:
        """Collect one complete text-only report for a non-interactive agent."""
        parts = []
        size = 0
        complete = False
        async with aclosing(self.stream(request)) as stream:
            async for event in stream:
                if complete or isinstance(event, ApprovalRequired):
                    raise ProviderError("Исполнитель запросил недоступное действие.")
                if isinstance(event, TextDelta):
                    size += len(event.text)
                    if size > 8000:
                        raise ProviderError("Отчёт слишком длинный.")
                    parts.append(event.text)
                elif isinstance(event, TurnCompleted):
                    complete = True
        text = "".join(parts).strip()
        if not complete or not text:
            raise ProviderError("Ответ не завершён.")
        return text

    def capabilities(self) -> dict[str, str | bool]:
        """Public capabilities of this connection. No provider settings or credentials."""
        return {}

    def reset(self) -> None:
        """Forget any connection-local tool context when starting a new dialogue."""

    async def cancel(self) -> StopStatus | None:
        """Stop remote work once per turn. Local harnesses have no remote result."""

    async def close(self) -> None:
        """Release connection-scoped resources on disconnect."""
