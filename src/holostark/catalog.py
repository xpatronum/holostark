"""Join public observations to trusted controls by (channel, agent), never by title."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .agents import IAgentRuntime
from .board import AgentFrame, DetailedAgent, ExecutionHead, ScreenAgent
from .errors import ProviderError
from .hub.monitoring import MonitorReport


class IAgentSource(Protocol):
    """Read-only sources supply cards and execution heads, never actions."""

    async def screen(self) -> AgentFrame: ...


class RecentRun(BaseModel):
    """Keep control state, private reports and raw tool data out of history."""

    model_config = ConfigDict(strict=True)
    execution: str = Field(pattern=r"^[\w][\w.-]{0,79}$")
    started_ms: int
    updated_ms: int
    state: str
    mode: str
    note: str | None = None
    trace: bool = False

    @classmethod
    def from_activity(cls, job: ExecutionHead):
        return cls(
            execution=job.execution,
            started_ms=job.started_ms,
            updated_ms=job.ts,
            state=job.state,
            mode="activity",
            note=job.title,
            trace=True,
        )


class IRunHistory(Protocol):
    async def recent(self, run: str, agent: str) -> list[RecentRun]: ...


class IHealthSource(Protocol):
    async def monitors(self, run: str | None) -> list[MonitorReport]: ...


class AgentCatalog:
    """One row per worker. Only the server runtime can contribute a command ID."""

    def __init__(
        self,
        runtime: IAgentRuntime,
        sources: Mapping[str, IAgentSource],
        histories: Mapping[str, IRunHistory],
        *,
        health: IHealthSource | None = None,
    ):
        self.runtime = runtime
        self.sources = dict(sources)
        self.histories = dict(histories)
        self.health = health

    async def history(self, run: str, agent: str) -> dict:
        pages = await asyncio.gather(
            *(self._optional(source.recent(run, agent)) for source in self.histories.values())
        )
        runs, unavailable = {}, []
        for name, page in zip(self.histories, pages, strict=True):
            if page is None:
                unavailable.append(name)
                continue
            for record in page:
                # The SDK keeps the same execution ID when publishing over the socket.
                # An unrelated trace may reuse that ID without owning the worker.
                key = record.mode, record.execution
                entry = runs.setdefault(key, {**record.model_dump(exclude_none=True), "sources": []})
                entry["sources"].append(name)
        items = sorted(runs.values(), key=lambda row: row["updated_ms"], reverse=True)
        return {"items": items[:50], "unavailable": unavailable}

    @staticmethod
    async def _optional(query):
        try:
            return await query
        except (ProviderError, ValidationError):
            # A disconnected workspace must not disable independent local controls.
            return None

    async def controls(self) -> list[dict]:
        """Supply attached SDK reports without polling workspace or health on every control refresh."""
        controls = await self.runtime.list()
        local = self.sources.get("local")
        if local is None or len(self.sources) == 1:
            # A standalone SDK board already sends these cards in its normal screen feed.
            return controls
        frame = await self._optional(local.screen())
        if frame is not None:
            targets = {(row["run"], row["agent"]): row for row in controls if row["type"] == "local"}
            for card in frame.cards:
                if row := targets.get((card.run, card.agent)):
                    self._observe(row, "local", card)
        return controls

    async def list(self, run: str | None = None) -> dict:
        # Discovery can attach new SDK bindings. Snapshot them before reading their history.
        controls = await self.runtime.list()
        rows = {}
        unavailable = []
        for control in controls:
            if run and control["run"] != run:
                continue
            key = control["run"], control["agent"]
            rows[key] = {**control, "sources": [control["type"]], "executions": []}

        queries = [self._optional(source.screen()) for source in self.sources.values()]
        if self.health:
            queries.append(self._optional(self.health.monitors(run)))
        frames = await asyncio.gather(*queries)
        observations = frames.pop() if self.health else []
        for name, frame in zip(self.sources, frames, strict=True):
            if frame is None:
                unavailable.append(name)
                continue
            for card in frame.cards:
                if not card.agent or (run and card.run != run):
                    continue
                row = self._entry(rows, name, card.run, card.agent)
                row["callsign"] = card.callsign
                self._observe(row, name, card)
            for job in frame.activity:
                if run and job.run != run:
                    continue
                row = self._entry(rows, name, job.run, job.agent)
                row["executions"].append(job.model_dump(exclude_none=True))
                self._latest(row, {"title": job.title, "ts": job.ts, "state": job.state})

        if observations is None and "workspace" not in unavailable:
            unavailable.append("health")
        for sample in observations or ():
            row = self._entry(rows, "health", sample.run, sample.agent)
            row["health"] = sample.model_dump(mode="json")
            if row["type"] == "observer":
                row["name"] = sample.name
                row.setdefault("state", "unavailable" if sample.error else "observed")

        return {"items": list(rows.values()), "unavailable": unavailable}

    @staticmethod
    def _entry(rows, source, run, agent):
        key = run, agent
        if key not in rows:
            rows[key] = {
                "run": run,
                "agent": agent,
                "name": agent,
                "type": "observer",
                "sources": [],
                "executions": [],
                "actions": [],
            }
        row = rows[key]
        if source not in row["sources"]:
            row["sources"].append(source)
        return row

    @classmethod
    def _observe(cls, row: dict, source: str, card: ScreenAgent):
        # LocalBoard synthesizes a queued card before the first SDK pass.
        if source == "local" and card.state == "queued":
            return
        report = {"title": card.title, "ts": card.ts, "state": card.state}
        if isinstance(card, DetailedAgent):
            if card.note:
                report["note"] = card.note
            if card.sdk_execution:
                report["sdk_execution"] = card.sdk_execution
        cls._latest(row, report)

    @staticmethod
    def _latest(row, report):
        current = row.get("report")
        if current:
            # The hub timestamps SDK updates on receipt. A delayed progress event
            # from the same pass cannot supersede a local result or a released lock.
            execution = current.get("sdk_execution")
            if execution and report["state"] == "working" and report.get("sdk_execution") == execution:
                return
            if current["ts"] >= report["ts"]:
                return
        row["report"] = report
        if row["type"] == "observer":
            row["state"] = report["state"]
