"""Event sources for offline schedules and resumable, addressed workspace delivery."""

from __future__ import annotations

import asyncio
import json
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol, TypeVar, runtime_checkable

import httpx

from .catalog import AgentSpec
from .manifest import Triggers
from .workspace import AgentMessage, AgentTask

T = TypeVar("T")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScheduleTick:
    """A scheduled invocation has no workspace payload."""


AgentEvent = AgentMessage | AgentTask | ScheduleTick


class IEventSource(ABC):
    """Wait for one event. None ends a finite source. Reads must support cancellation."""

    @abstractmethod
    async def receive(self) -> AgentEvent | None: ...

    async def acknowledge(self, event: AgentEvent) -> None:
        """Commit delivery after a successful callback, if the transport needs it."""
        return None


class Schedule(IEventSource):
    def __init__(self, seconds: int):
        self.seconds = seconds

    async def receive(self) -> ScheduleTick:
        # Fixed delay. A slow or paused worker never builds a backlog of ticks.
        await asyncio.sleep(self.seconds)
        return ScheduleTick()


@runtime_checkable
class IWorkspaceStream(Protocol):
    def client(self) -> httpx.AsyncClient: ...


async def _retry(operation: Callable[[], Awaitable[T]]) -> T:
    delay = 0.25
    while True:
        try:
            return await operation()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code < 500:
                raise ValueError("Check the agent subscription and update the HoloStark workspace.") from None
        except (httpx.TransportError, ConnectionError):
            pass
        if delay == 0.25:
            logger.warning("Workspace disconnected. Start 'holostark workspace'. Retrying automatically.")
        await asyncio.sleep(delay)
        delay = min(delay * 2, 10)


class WorkspaceEvents(IEventSource):
    def __init__(self, spec: AgentSpec, triggers: Triggers, client: IWorkspaceStream):
        self._client = client
        self._identity = {"run": spec.run, "agent": spec.agent}
        self._params = {**self._identity, "messages": triggers.messages, "tasks": triggers.tasks}

    async def check_version(self) -> None:
        """Avoid registering a listening card on an older, running Hub."""
        try:
            async with self._client.client() as client:
                status = await client.get("/readyz", timeout=2)
        except httpx.TransportError:
            return  # Starting offline is supported. receive() reconnects.
        if status.status_code >= 500:
            return
        try:
            if status.is_success and status.json().get("agent_events") == 1:
                return
        except (ValueError, AttributeError):
            pass
        raise ValueError(
            "This workspace lacks agent events. Restart 'holostark workspace' from this version."
        )

    async def receive(self) -> AgentMessage | AgentTask:
        return await _retry(self._receive)

    async def _receive(self) -> AgentMessage | AgentTask:
        async with (
            self._client.client() as client,
            client.stream("GET", "/api/agent-events", params=self._params, timeout=20) as response,
        ):
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.startswith("data: "):
                    continue
                try:
                    data = json.loads(line[6:])
                    if isinstance(data, dict) and len(data) == 1:
                        if "message" in data:
                            return AgentMessage.model_validate(data["message"])
                        if "task" in data:
                            return AgentTask.model_validate(data["task"])
                except (ValueError, RecursionError):
                    pass
                raise ValueError("Invalid workspace delivery.")
        raise ConnectionError("Changefeed ended")

    async def acknowledge(self, event: AgentEvent) -> None:
        if not isinstance(event, AgentMessage):
            return

        async def commit() -> None:
            async with self._client.client() as client:
                response = await client.post(f"/api/agent-events/{event.id}/ack", json=self._identity)
                response.raise_for_status()
                if response.json() != {"id": event.id, **self._identity}:
                    raise ValueError("Invalid message receipt.")

        await _retry(commit)
