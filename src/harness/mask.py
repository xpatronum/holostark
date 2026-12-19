"""Typed events for a single turn. Only TextDelta is eligible for speech."""
import abc
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import ClassVar


@dataclass(frozen=True)
class AgentRequest:
    """A fresh snapshot with system instructions, completed exchanges and the new query."""

    messages: list[dict[str, str]]


class AgentEvent:
    """An event from an agent runtime."""


@dataclass(frozen=True)
class TextDelta(AgentEvent):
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


class Activity(AgentEvent):
    stage: ClassVar[str]


class ToolStarted(Activity):
    stage = "tool_started"


class ToolCompleted(Activity):
    stage = "tool_completed"


class SubagentStarted(Activity):
    stage = "subagent_started"


class ApprovalRequired(Activity):
    stage = "approval_required"


class TurnCompleted(AgentEvent):
    """Terminal success. An interrupted or failed stream never emits this event."""


class IAgentHarness(abc.ABC):
    """One harness per connection. Release per-turn resources when the stream closes."""

    @abc.abstractmethod
    def stream(self, request: AgentRequest) -> AsyncIterator[AgentEvent]:
        """End with TurnCompleted or raise ProviderError with a safe message."""

    async def cancel(self) -> None:
        """Stop remote work that would outlive cancellation of the local stream."""

    async def close(self) -> None:
        """Release connection-scoped resources on disconnect."""
