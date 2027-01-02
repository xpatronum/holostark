"""Native Python contract for persistent agents, independent of the web and voice stacks."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Callable
from enum import Enum, IntEnum
from threading import Lock
from typing import Generic, TypeVar, cast


class AgentState(str, Enum):
    ENABLED = "enabled"
    LISTENING = "listening"
    RUNNING = "running"
    STOPPING = "stopping"
    PAUSED = "paused"
    UNAVAILABLE = "unavailable"


class RunResult(IntEnum):
    """Outcome of a worker invocation. Delivery receipts belong to the agent."""

    OK = 0
    FAILED = 1
    BUSY = 2


class IAgent(ABC):
    """A persistent worker. The scheduler owns run(), the workspace owns controls."""

    @abstractmethod
    def run(self) -> RunResult:
        """Perform one pass, respecting pauses, exclusive ownership and the agent's policy."""

    @abstractmethod
    def status(self) -> AgentState:
        """Read the actual control state without starting work."""

    @abstractmethod
    def pause(self) -> AgentState:
        """Prevent new work and allow an active operation to drain."""

    @abstractmethod
    def resume(self) -> AgentState:
        """Enable future passes without submitting work immediately."""


A = TypeVar("A", bound=IAgent)
T = TypeVar("T")


class AgentHost(Generic[A]):
    """Async workspace access to a trusted Python agent. Only server code chooses methods."""

    def __init__(self, agent: A):
        self.agent = agent
        self._control = Lock()

    async def run(self) -> RunResult:
        # A long pass must leave pause() available. The worker owns its execution lock.
        return await asyncio.to_thread(self.agent.run)

    async def status(self) -> AgentState:
        return await asyncio.to_thread(self.agent.status)

    async def pause(self) -> AgentState:
        return await self.change(lambda agent: agent.pause())

    async def resume(self) -> AgentState:
        return await self.change(lambda agent: agent.resume())

    async def change(self, action: Callable[[A], T]) -> T:
        # Cancelling an HTTP request cannot stop its thread. Hold the lock in the
        # thread until the mutation finishes, even if the caller has gone away.
        def mutate() -> T:
            with self._control:
                return action(self.agent)

        return await asyncio.to_thread(mutate)


class AgentRegistry:
    """Only trusted startup code can register instances. No dynamic command lookup."""

    def __init__(self) -> None:
        self._hosts: dict[str, AgentHost[IAgent]] = {}

    def register(self, key: str, agent: IAgent) -> None:
        if not key or key in self._hosts:
            raise ValueError("Missing or duplicate agent key")
        if not isinstance(agent, IAgent):
            raise TypeError("Expected an IAgent implementation")
        self._hosts[key] = AgentHost(agent)

    def require(self, key: str, contract: type[A]) -> AgentHost[A]:
        host = self._hosts[key]
        if not issubclass(contract, IAgent) or not isinstance(host.agent, contract):
            raise TypeError(f"Agent {key!r} does not implement {contract.__name__}")
        return cast(AgentHost[A], host)
