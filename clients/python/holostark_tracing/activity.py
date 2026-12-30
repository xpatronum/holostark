"""Publish public execution updates to a connected native workspace."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal, NotRequired, TypedDict
from uuid import uuid4

from .workspace import HoloStarkBoard


class Usage(TypedDict):
    """Cumulative counts for this execution only. Cached and reasoning counts are subsets."""

    input_tokens: int
    output_tokens: int
    cached_input_tokens: NotRequired[int]
    reasoning_output_tokens: NotRequired[int]


@dataclass(slots=True)
class Activity:
    """One execution. Use a fresh instance per job and retry a failed call with the same arguments."""

    board: HoloStarkBoard
    run: str
    agent: str
    title: str
    role: str | None = None
    model: str | None = None
    parent: str | None = None
    execution: str = field(default_factory=lambda: uuid4().hex)
    task_id: str | None = None
    trace_tools: bool = True
    _seq: int = field(default=0, init=False)
    _finished: bool = field(default=False, init=False)
    _pending: dict[str, Any] | None = field(default=None, init=False, repr=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)

    @property
    def _active(self) -> bool:
        return self._seq > 0 and not self._finished and (self._pending is None or self._pending["kind"] != "final")

    def child(self, agent: str, title: str, *, role: str | None = None, model: str | None = None) -> Activity:
        if not self._active:
            raise RuntimeError("Parent execution is not active")
        return Activity(
            self.board,
            self.run,
            agent,
            title,
            role=role,
            model=model,
            parent=self.execution,
            trace_tools=self.trace_tools,
        )

    async def _trace(self, events: list[dict[str, Any]], *, execution: str | None = None) -> bool:
        try:
            async with asyncio.timeout(0.5):
                await self.board.trace(self.run, execution or self.execution, events)
            return True
        except Exception:
            # Optional telemetry must never replace a tool's return value or exception.
            return False

    @asynccontextmanager
    async def tool(self, tool: str, *, label: str | None = None) -> AsyncIterator[None]:
        """Trace one attempt. Use only a stable tool name and a short public label."""
        if not self.trace_tools or not self._active:
            yield
            return
        span_id = uuid4().hex
        start = {"kind": "tool.start", "span_id": span_id, "ts": time.time_ns() // 1_000_000, "tool": tool}
        if label:
            start["label"] = label
        confirmed = False
        started = None
        outcome = "error"
        try:
            confirmed = await self._trace([start])
            started = time.monotonic_ns()
            yield
            outcome = "ok"
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            result = {
                "kind": "tool.result",
                "span_id": span_id,
                "ts": time.time_ns() // 1_000_000,
                "duration_ms": (time.monotonic_ns() - started) // 1_000_000 if started is not None else 0,
                "outcome": outcome,
            }
            # A lost receipt may mean the start is already stored. Replay it unchanged.
            await self._trace([result] if confirmed else [start, result])

    async def start(self, text: str | None = None, *, usage: Usage | None = None) -> None:
        await self._send("status", "working", text, usage, initial=True)
        if self.parent and self.trace_tools:
            # Only a child whose start was acknowledged belongs in its parent's journal.
            event = {
                "kind": "agent.link",
                "span_id": uuid4().hex,
                "ts": time.time_ns() // 1_000_000,
                "relation": "spawn",
                "target": self.agent,
                "target_execution": self.execution,
            }
            await self._trace([event], execution=self.parent)

    async def status(
        self, text: str, *, state: Literal["working", "queued", "blocked"] = "working", usage: Usage | None = None
    ) -> None:
        """Publish a short public update for the live overview."""
        await self._send("status", state, text, usage)

    async def progress(self, text: str, *, usage: Usage | None = None) -> None:
        await self._send("progress", "working", text, usage)

    async def finish(
        self, text: str, *, state: Literal["done", "blocked", "stopped"] = "done", usage: Usage | None = None
    ) -> None:
        await self._send("final", state, text, usage)

    async def _send(
        self, kind: str, state: str, text: str | None, usage: Usage | None, *, initial: bool = False
    ) -> None:
        async with self._lock:
            if self._finished or initial != (self._seq == 0):
                raise RuntimeError("Start once, report progress, then finish once")
            event: dict[str, Any] = {
                "run": self.run,
                "execution": self.execution,
                "agent": self.agent,
                "parent": self.parent,
                "task_id": self.task_id if initial and self.parent is None else None,
                "title": self.title,
                "role": self.role,
                "model": self.model,
                "state": state,
                "kind": kind,
                "text": text,
                "usage": usage.copy() if usage is not None else None,
            }
            # A timed-out progress write may already exist. Reuse its number only
            # for an exact retry, so a later result can still close this execution.
            if self._pending and self._pending != event:
                if initial or self._pending["kind"] == "final":
                    raise RuntimeError("Retry the unconfirmed start or finish unchanged")
                self._seq += 1
            self._pending = event
            await self.board.activity(
                {key: value for key, value in event.items() if value is not None} | {"seq": self._seq}
            )
            self._pending = None
            self._seq += 1
            self._finished = kind == "final"
