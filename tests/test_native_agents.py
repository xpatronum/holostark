"""Small CPU-only workers exercise the native interface without a workspace or database."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.holostark.agent import AgentRegistry, AgentState, IAgent, RunResult
from src.holostark.hub import extension


class Counter(IAgent):
    def __init__(self):
        self.state = AgentState.ENABLED
        self.count = 0

    def status(self):
        return self.state

    def run(self):
        self.count += 1
        return RunResult.OK

    def pause(self):
        self.state = AgentState.PAUSED
        return self.state

    def resume(self):
        self.state = AgentState.ENABLED
        return self.state


def test_trusted_registration_is_lazy_and_typed(monkeypatch):
    agent = Counter()
    register = Mock(side_effect=lambda registry: registry.register("counter", agent))
    monkeypatch.setattr(
        extension, "plugin", lambda: SimpleNamespace(register_agents=register)
    )
    extension.agents.cache_clear()
    try:
        host = extension.agents().require("counter", Counter)
        assert host is extension.agents().require("counter", IAgent)
        assert host.agent is agent
        register.assert_called_once()
        assert agent.count == 0
        assert asyncio.run(host.run()) is RunResult.OK
        assert agent.count == 1
    finally:
        extension.agents.cache_clear()


def test_no_implicit_or_ambiguous_dispatch():
    class Other(Counter):
        pass

    registry = AgentRegistry()
    with pytest.raises(TypeError):
        registry.register("missing", object())
    with pytest.raises(KeyError):
        registry.require("missing", IAgent)
    registry.register("agent", Counter())
    with pytest.raises(ValueError):
        registry.register("agent", Counter())
    with pytest.raises(TypeError):
        registry.require("agent", Other)


def test_control_changes_do_not_block_the_event_loop_or_overlap_on_cancellation():
    registry = AgentRegistry()
    registry.register("example", Counter())
    host = registry.require("example", Counter)
    started, release = threading.Event(), threading.Event()

    def delayed_pause(agent):
        started.set()
        assert release.wait(5)
        return agent.pause()

    async def exercise():
        pending = asyncio.create_task(host.change(delayed_pause))
        assert await asyncio.to_thread(started.wait, 2)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        resume = asyncio.create_task(host.resume())
        try:
            assert await host.status() is AgentState.ENABLED
            assert not resume.done()
        finally:
            release.set()
        assert await resume is AgentState.ENABLED
        assert await host.pause() is AgentState.PAUSED
        assert host.agent.count == 0

    asyncio.run(exercise())
