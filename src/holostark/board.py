"""Local HoloStark API clients. Only the console can submit reviewed drafts."""

import asyncio
import json
import time
from collections import Counter
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, OnErrorOmit, ValidationError

from .errors import Conflict, ProviderError

WORKSPACE_RESPONSE_BYTES = 4 * 1024 * 1024


class Channel(BaseModel):
    run: str
    title: str


class Project(BaseModel):
    id: str
    title: str
    chats: list[Channel]


class Entry(BaseModel):
    run: str
    title: str
    state: str
    ts: int


class Agent(Entry):
    callsign: str
    role: str


class Task(Entry):
    owner: str | None = None
    agent: str | None = None


class BoardQuery(BaseModel):
    """Only local filters. No URL, table, operation or query language from the model."""

    model_config = ConfigDict(extra="forbid", strict=True)
    view: Literal["overview", "projects", "agents", "tasks"]
    metric: Literal["tasks", "agents"] | None = Field(default=None, description="Which status chart to show")
    project: str = Field(default="", max_length=128, description="Project ID, empty for all projects")
    state: str = Field(default="", max_length=32, description="Exact state, empty for all states")
    offset: int = Field(default=0, ge=0, le=1000000)


class Workspace(BaseModel):
    # The tool and backlog only see this projection. Do not include event history.
    projects: list[Project]
    cards: list[Agent]
    tasks: list[Task]

    def inspect(self, query: BoardQuery) -> dict:
        projects = [p for p in self.projects if not query.project or p.id == query.project]
        if query.project and not projects:
            return {"error": "Unknown project. Use overview without a project filter."}
        channels = {c.run: (p.id, c.title) for p in projects for c in p.chats}
        agents = [a for a in self.cards if a.run in channels]
        tasks = [t for t in self.tasks if t.run in channels]
        if query.view == "overview":
            return {
                "projects": len(projects),
                "channels": len(channels),
                "agents_by_state": dict(Counter(a.state for a in agents)),
                "tasks_by_state": dict(Counter(t.state for t in tasks)),
            }
        if query.view == "projects":
            return {"total": len(projects), "items": [
                {"id": p.id, "title": p.title[:100], "channels": len(p.chats)}
                for p in projects[query.offset:query.offset + 20]
            ]}
        rows = agents if query.view == "agents" else tasks
        if query.state:
            rows = [row for row in rows if row.state == query.state]
        rows.sort(key=lambda row: row.ts, reverse=True)
        items = []
        for row in rows[query.offset:query.offset + 20]:
            project, channel = channels[row.run]
            item = {"project": project, "channel": channel[:100], "title": row.title[:180],
                    "state": row.state, "updated_ms": row.ts}
            if isinstance(row, Agent):
                item["agent"] = row.callsign[:80]
            else:
                item["owner"] = (row.owner or row.agent or "")[:80]
            items.append(item)
        return {"total": len(rows), "items": items}


class StatusChange(Entry):
    callsign: str = ""


class ScreenAgent(Agent):
    agent: str | None = None


class DetailedAgent(ScreenAgent):
    note: str | None = None
    sdk_execution: str | None = None


class ExecutionHead(Entry):
    agent: str
    execution: str
    parent: str | None = None
    kind: str
    started_ms: int
    seq: int
    step_seq: int | None = None


class AgentFrame(BaseModel):
    """Public worker metadata for the catalog. A source cannot supply control IDs."""

    cards: list[ScreenAgent]
    activity: list[OnErrorOmit[ExecutionHead]] = Field(default_factory=list)


class BoardFrame(Workspace, AgentFrame):
    """Local screen projection. Ignore malformed history without losing current status."""

    cards: list[ScreenAgent]
    events: list[OnErrorOmit[StatusChange]] = Field(default_factory=list)


class DetailedEvent(StatusChange):
    note: str = ""


class DetailedTask(Task):
    body: str = ""
    result: str | None = None


class DetailedFrame(BoardFrame):
    cards: list[DetailedAgent]
    tasks: list[DetailedTask]
    events: list[OnErrorOmit[DetailedEvent]] = Field(default_factory=list)
    supports_traces: bool = False


class IBoardReader(Protocol):
    async def snapshot(self) -> Workspace: ...


def task_title(text: str) -> str:
    """The queue shows a single line and retains longer instructions in the body."""
    line = " ".join(text.split())
    return line if len(line) <= 140 else line[:139] + "…"


class TaskDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    run: str = Field(pattern=r"^[\w][\w.-]{0,79}$")
    text: str = Field(min_length=1, max_length=1600)


class IBacklog(Protocol):
    async def enqueue(self, draft: TaskDraft) -> None: ...


class HoloStarClient:
    """A local endpoint, with no proxy, redirect or TCP fallback for Unix sockets."""

    def __init__(self, port: int, *, socket: str | None = None, transport: httpx.AsyncBaseTransport | None = None):
        self.origin = "http://127.0.0.1" if socket else f"http://127.0.0.1:{port}"
        self._socket = socket
        self._transport = transport

    def client(self):
        transport = self._transport
        if self._socket and transport is None:
            transport = httpx.AsyncHTTPTransport(uds=self._socket, trust_env=False)
        return httpx.AsyncClient(base_url=self.origin, trust_env=False, follow_redirects=False, transport=transport)

    async def request_json(self, endpoint: str, payload=None, *, params=None, headers=None,
                           expected=dict, accepted=False):
        method = "GET" if payload is None else "POST"
        try:
            async with asyncio.timeout(4), self.client() as client, client.stream(
                method, "/api/" + endpoint, headers=headers, params=params, json=payload
            ) as response:
                if response.status_code == 409:
                    raise Conflict("Состояние изменилось. Проверьте данные перед повтором.")
                response.raise_for_status()
                if accepted and response.status_code != 202:
                    raise ValueError
                body = bytearray()
                async for block in response.aiter_bytes():
                    if len(body) + len(block) > WORKSPACE_RESPONSE_BYTES:
                        raise ValueError
                    body.extend(block)
                data = json.loads(body)
                if not isinstance(data, expected):
                    raise TypeError
                return data
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError, RecursionError) as exc:
            raise ProviderError("Нет подтверждения от сервиса агента. Проверьте статус.") from exc


class HoloStarBacklog(HoloStarClient):
    """Submit one unassigned task. Never retry a write with an unknown outcome."""

    def __init__(self, port: int, reader: IBoardReader, *, socket=None, transport=None):
        super().__init__(port, socket=socket, transport=transport)
        self._reader = reader

    async def enqueue(self, draft: TaskDraft) -> None:
        workspace = await self._reader.snapshot()
        if not any(c.run == draft.run for p in workspace.projects for c in p.chats):
            raise ProviderError("Канал не найден. Обновите доску.")
        title = task_title(draft.text)
        data = {"run": draft.run, "title": title, "body": draft.text if title != draft.text else ""}
        try:
            async with asyncio.timeout(8), self.client() as client:
                response = await client.post("/api/tasks", json=data)
                response.raise_for_status()
                result = response.json()
                if (not isinstance(result, dict) or not result.get("id") or result.get("state") != "queued"
                        or result.get("run") != draft.run):
                    raise ValueError
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            raise ProviderError("Отправка не подтверждена. Перед повтором проверьте доску.") from exc


class HoloStarReader(HoloStarClient):
    """Share a short snapshot across concurrent console views and voice requests."""

    def __init__(self, port: int, *, socket=None, transport=None, interactive=False, activity=False):
        super().__init__(port, socket=socket, transport=transport)
        self._frame_type = DetailedFrame if interactive else BoardFrame
        self._activity = activity and interactive and socket is not None
        self._lock = asyncio.Lock()
        self._snapshot: Workspace | None = None
        self._frame: BoardFrame | None = None
        self._expires = 0.0

    def invalidate(self):
        self._expires = 0.0

    async def screen(self) -> BoardFrame:
        await self.snapshot()
        assert self._frame is not None
        return self._frame

    async def snapshot(self) -> Workspace:
        async with self._lock:
            if self._snapshot is not None and time.monotonic() < self._expires:
                return self._snapshot
            try:
                async with asyncio.timeout(6), self.client() as client, client.stream(
                    "GET", "/api/workspace", params={"activity": True} if self._activity else None
                ) as response:
                    response.raise_for_status()
                    data = bytearray()
                    async for block in response.aiter_bytes():
                        if len(data) + len(block) > WORKSPACE_RESPONSE_BYTES:
                            raise ProviderError("Слишком большой ответ HoloStark.")
                        data.extend(block)
                    current = self._frame_type.model_validate_json(data)
            except (httpx.HTTPError, TimeoutError, ValidationError) as exc:
                raise ProviderError("Нет связи с доской HoloStark. Проверьте API и RethinkDB.") from exc
            current.events = sorted(current.events, key=lambda e: e.ts, reverse=True)[:250]
            if not self._activity:
                current.activity = []
                if isinstance(current, DetailedFrame):
                    current.supports_traces = False
            self._frame = current
            # Keep technical agent IDs and timeline events out of the assistant's view.
            self._snapshot = Workspace.model_validate(current.model_dump(exclude={"events"}))
            self._expires = time.monotonic() + 2
            return self._snapshot
