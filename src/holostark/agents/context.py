"""Public contract for a function selected by an agent YAML file."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..errors import AgentError
from .workspace import AgentChannel, AgentMessage, AgentTask, TaskQueue


@dataclass(frozen=True)
class AgentContext:
    """HoloStark passes a fresh context as the only argument to check(ctx).

    agent: ID from the YAML filename, without its extension.
    run: Workspace channel from the YAML run field (default "demo").
    directory: Absolute directory containing the YAML, independent of the shell.
    paths: Named Path objects resolved relative to directory.
    settings: Per-run JSON-compatible settings, exactly as defined in the YAML.
    progress: Publish a short public update during this invocation.
    instructions: Text from instructions or instructions_file, otherwise "".
        Python handlers choose how to use it. It is never executed as code.
    """

    agent: str
    run: str
    directory: Path = field(repr=False)
    paths: dict[str, Path] = field(repr=False)
    settings: dict[str, object] = field(repr=False)
    progress: Callable[[str], None] = field(repr=False)
    instructions: str = field(default="", repr=False)
    _channel: AgentChannel | None = field(default=None, repr=False, kw_only=True)

    def _connected(self) -> AgentChannel:
        if self._channel is None:
            raise AgentError("Workspace disabled. Use --publish or load_agent(..., workspace=local_workspace()).")
        return self._channel

    async def messages(self, *, limit: int = 50, before: str | None = None) -> list[AgentMessage]:
        """Read team, received and sent comments, newest first. Reading never consumes them."""
        return await self._connected().messages(limit, before)

    async def send(self, to: str | None, text: str) -> AgentMessage:
        """Post a visible comment to another agent or to the team (to=None)."""
        return await self._connected().send(to, text)

    async def delegate(self, agent: str, task: str) -> AgentTask:
        """Queue an assignment in this channel. The recipient runs on its own schedule."""
        return await self.tasks.assign(agent, task)

    @property
    def tasks(self) -> TaskQueue:
        """Read, claim and finish assignments during this pass."""
        return TaskQueue(self._connected())
