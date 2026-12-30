"""Opt-in screen actions for an existing workspace. Nothing here is a voice tool."""
import re
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .board import HoloStarReader
from .catalog import RecentRun
from .errors import ProviderError
from .hub.api.schemas import DiscoveryCounts
from .hub.monitoring import MAX_SOURCES, MonitorReport
from .workspace import (
    ActivityEvent,
    ChannelName,
    Key,
    Message,
    NewTask,
    ProjectName,
    State,
    TraceBatch,
)


class Record(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    agent: str
    run: Key


class Execution(Record):
    state: State
    started_ms: int
    updated_ms: int
    mode: str
    reasons: list[str] = Field(default_factory=list)
    tool_calls: int | None = None
    discovery: DiscoveryCounts | None = None
    outcomes: dict[str, int | list[int]] | None = None


class WorkerRun(Execution):
    execution_id: Key


class Post(Record):
    id: Key
    author: str
    text: str
    ts: int


class Series(BaseModel):
    name: str
    values: list[float] = Field(max_length=120, min_length=1)


class Chart(BaseModel):
    type: Literal["bar", "line"]
    labels: list[str] = Field(max_length=120, min_length=1)
    series: list[Series] = Field(max_length=6, min_length=1)
    unit: str = ""


class Report(Post):
    title: str
    math: str = ""
    chart: Chart | None = None


class SocketJournal:
    """Fixed telemetry operations over the same private workspace socket."""

    def __init__(self, reader: HoloStarReader):
        self.reader = reader

    async def record_activity(self, data: ActivityEvent):
        try:
            return await self.reader.request_json("activity", data.model_dump(exclude_none=True))
        finally:
            self.reader.invalidate()

    async def record_trace(self, data: TraceBatch):
        return await self.reader.request_json("traces", data.model_dump(exclude_none=True))

    async def _read(self, path, **filters):
        return await self.reader.request_json(path, params={k: v for k, v in filters.items() if v is not None})

    async def activity(self, run, agent, parent, before, execution):
        return await self._read("activity", run=run, agent=agent, parent=parent, before=before, execution=execution)

    async def activity_events(self, run, execution, before, *, steps=False):
        return await self._read("activity/events", run=run, execution=execution, before=before, steps=steps)

    async def traces(self, run, execution, before, known):
        return await self._read("traces", run=run, execution=execution, before=before, known=known)


class HoloStarCollaboration:
    """Reuse the board connection and invalidate its read cache after a manual write."""

    def __init__(self, reader: HoloStarReader):
        self.reader = reader

    async def _create(self, endpoint, data, field):
        try:
            result = await self.reader.request_json(endpoint, data.model_dump(exclude_none=True))
        finally:
            self.reader.invalidate()
        if not isinstance(result.get(field), str) or not result[field]:
            raise ProviderError("Сохранение не подтверждено. Проверьте доску.")
        return {field: result[field]}

    async def project(self, data: ProjectName):
        return await self._create("projects", data, "id")

    async def channel(self, data: ChannelName):
        return await self._create("channels", data, "run")

    async def task(self, data: NewTask):
        return await self._create("tasks", data, "id")

    async def post(self, data: Message):
        return await self._create("messages", data, "id")

    @staticmethod
    def _parse(rows, model, run, agent=None):
        try:
            if not isinstance(rows, list):
                raise TypeError
            items = [model.model_validate(row) for row in rows]
            if any((run and item.run != run) or (agent and item.agent != agent) for item in items):
                raise ValueError
            return items
        except (TypeError, ValueError) as exc:
            raise ProviderError("Не удалось подтвердить данные канала.") from exc

    async def monitors(self, run: str | None):
        rows = await self.reader.request_json("monitors", params={"run": run} if run else {}, expected=list)
        items = self._parse(rows, MonitorReport, run)
        if len(items) > MAX_SOURCES or len({(item.run, item.agent) for item in items}) != len(items):
            raise ProviderError("Could not validate the list of monitors.")
        return items

    async def messages(self, run: str):
        rows = await self.reader.request_json("messages", params={"run": run, "limit": 100}, expected=list)
        return self._parse(rows, Post, run)[::-1]

    async def reports(self, run: str, agent: str, before: str | None):
        params = {"run": run, "agent": agent, "kind": "report", "limit": 20}
        if before:
            params["before"] = before
        rows = await self.reader.request_json("posts", params=params, expected=list)
        items = self._parse(rows, Report, run, agent)
        return {"items": items, "next": items[-1].id if len(items) == 20 else None}

    async def executions(self, run: str | None, before: str | None):
        params = {"run": run} if run else {}
        if before:
            if not re.fullmatch(r"[0-9]{1,16}:[a-f0-9]{64}", before):
                raise HTTPException(422)
            params["before"] = before
        data = await self.reader.request_json("executions", params=params)
        return {"items": self._parse(data.get("items"), Execution, run), "next": data.get("next")}

    async def recent(self, run: str, agent: str) -> list[RecentRun]:
        data = await self.reader.request_json("executions", params={"run": run, "agent": agent})
        items = self._parse(data.get("items"), WorkerRun, run, agent)
        return [RecentRun(execution=item.execution_id, mode=item.mode, state=item.state,
                          started_ms=item.started_ms, updated_ms=item.updated_ms) for item in items]
