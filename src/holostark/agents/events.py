"""One resident Python agent, one callback at a time, with bounded input."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable, Iterable
from pathlib import Path

from ..agent import RunResult
from ..errors import AgentError
from .catalog import AgentSpec
from .context import AgentContext
from .manifest import AgentManifest, EventManifest, Triggers
from .runtime import _module, _YamlAgent
from .subscription import AgentEvent, IEventSource, IWorkspaceStream, Schedule, ScheduleTick, WorkspaceEvents
from .workspace import AgentMessage, AgentTask, IAgentWorkspace, local_workspace


class Agent:
    """Override only the async callbacks enabled in the manifest."""

    async def on_message(self, ctx: AgentContext, message: AgentMessage) -> str | None:
        raise NotImplementedError

    async def on_task(self, ctx: AgentContext, task: AgentTask) -> str | None:
        raise NotImplementedError

    async def on_schedule(self, ctx: AgentContext) -> str | None:
        raise NotImplementedError


def _load(spec: AgentSpec, config: EventManifest) -> Agent:
    entry, symbol = config.target(spec.directory)
    try:
        cls = getattr(_module(entry, spec.manifest), symbol)
        if not isinstance(cls, type) or not issubclass(cls, Agent):
            raise TypeError
        handler = cls()
    except (Exception, SystemExit, asyncio.CancelledError) as exc:
        raise ValueError(f"Check the Python Agent class ({type(exc).__name__}).") from None
    triggers = config.triggers
    for name, enabled, size in (
        ("on_message", triggers.messages, 2),
        ("on_task", triggers.tasks, 2),
        ("on_schedule", triggers.schedule, 1),
    ):
        if not enabled:
            continue
        method = getattr(handler, name)
        try:
            if getattr(cls, name) is getattr(Agent, name) or not inspect.iscoroutinefunction(method):
                raise TypeError
            inspect.signature(method).bind(*([None] * size))
        except (ValueError, TypeError):
            raise ValueError(f"Implement async {name} with the expected arguments.") from None
    return handler


class _EventWorker(_YamlAgent):
    def __init__(self, spec, publish, workspace, config: EventManifest, loop: asyncio.Runner):
        super().__init__(spec, publish, workspace)
        self.config = config
        self.handler = _load(spec, config)
        self.loop = loop
        self.event: AgentEvent

    def check(self) -> str:
        # Use the same execution lock, journal and context lifetime as check(ctx).
        config = self.config
        instructions = config.read_instructions(self.directory)
        ctx = self._context(config, instructions)
        return self.loop.run(self._dispatch(ctx, self.event))

    async def _dispatch(self, ctx: AgentContext, event: AgentEvent) -> str:
        triggers = self.config.triggers
        if isinstance(event, (AgentMessage, AgentTask)) and (event.run, event.agent) != (ctx.run, ctx.agent):
            raise AgentError("Unexpected event for this agent.")
        if isinstance(event, ScheduleTick) and triggers.schedule:
            summary = await self.handler.on_schedule(ctx)
        elif isinstance(event, AgentMessage) and triggers.messages and event.author != ctx.agent:
            summary = await self.handler.on_message(ctx, event)
        elif isinstance(event, AgentTask) and triggers.tasks and _assigned(event):
            claimed = await ctx.tasks.claim_delivery(event)
            if claimed is None:
                return "Assignment changed"
            summary = await self.handler.on_task(ctx, claimed)
        else:
            raise AgentError("Unexpected event for this subscription.")
        return "Event handled" if summary is None else summary

    def listen(self, sources: Iterable[IEventSource]) -> RunResult:
        # One outstanding read per source. Re-arm only after successful delivery.
        loop = self.loop.get_loop()
        reads = {loop.create_task(source.receive()): source for source in sources}
        while reads:
            done, _ = self.loop.run(asyncio.wait(reads, return_when=asyncio.FIRST_COMPLETED))
            for read in done:
                source = reads.pop(read)
                event = read.result()
                if event is None:
                    continue
                self.event = event
                while (result := self.run()) == RunResult.BUSY:
                    self.loop.run(asyncio.sleep(0.25))
                if result != RunResult.OK:
                    return result
                reads[loop.create_task(_advance(source, event))] = source
        return RunResult.OK


async def _advance(source: IEventSource, event: AgentEvent) -> AgentEvent | None:
    # A slow ACK must not block an independent timer or another event source.
    await source.acknowledge(event)
    return await source.receive()


def _assigned(task: AgentTask) -> bool:
    return task.state == "queued" and task.owner is None and not task.tracking


async def _sources(
    spec: AgentSpec, triggers: Triggers, workspace: IAgentWorkspace | None
) -> list[IEventSource]:
    sources: list[IEventSource] = []
    if triggers.workspace:
        if not isinstance(workspace, IWorkspaceStream):
            raise ValueError("Supply event sources for a custom workspace.")
        inbox = WorkspaceEvents(spec, triggers, workspace)
        await inbox.check_version()
        sources.append(inbox)
    if seconds := triggers.seconds:
        sources.append(Schedule(seconds))
    return sources


def serve_agent(
    spec: AgentSpec | str | Path,
    publish: Callable[[dict], None] | None = None,
    *,
    workspace: IAgentWorkspace | None = None,
    sources: Iterable[IEventSource] | None = None,
) -> RunResult:
    """Serve a trusted YAML agent in the foreground until stopped or a callback fails."""
    if not isinstance(spec, AgentSpec):
        spec = AgentSpec.from_file(spec)
    if not spec.event_driven:
        raise ValueError("Expected a YAML agent with triggers.")
    socket = None
    if sources is None and spec.needs_workspace:
        from ..hub.cli import HookOutbox, address

        socket = address()
        if workspace is None:
            workspace = local_workspace()
            if publish is None:
                publish = HookOutbox(socket).send
    with spec.listen(socket) as acquired:
        if not acquired:
            return RunResult.BUSY
        config, revision = AgentManifest.read(spec.manifest)
        if not isinstance(config, EventManifest) or revision != spec.revision:
            raise ValueError("Reload the agent after changing its manifest.")
        with asyncio.Runner() as loop:
            if sources is None:
                sources = loop.run(_sources(spec, config.triggers, workspace))
            worker = _EventWorker(spec, publish, workspace, config, loop)
            if publish:
                publish(
                    dict(
                        run=spec.run,
                        agent=spec.agent,
                        title=spec.title,
                        state="queued",
                        note="Listening for events",
                    )
                )
            return worker.listen(sources)
