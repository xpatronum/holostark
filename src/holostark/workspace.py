"""Console-only workspace API. The harness receives a separate, projected reader."""
import asyncio
import re
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Annotated, Literal, Protocol

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from pydantic import AfterValidator, Field, StringConstraints, model_validator

from .board import AgentFrame, DetailedAgent, ExecutionHead, TaskDraft, Workspace
from .catalog import RecentRun
from .config import Settings
from .errors import ProviderError
from .live_summary import summarize

Key = Annotated[str, Field(pattern=r"^[\w][\w.-]{0,79}$")]
State = Literal["queued", "working", "blocked", "done", "stopped"]
Count = Annotated[int, Field(ge=0, le=2**53 - 1)]
ActivityCursor = Annotated[str, Field(pattern=r"^[0-9]{1,15}:[a-f0-9]{64}$")]
EventCursor = Annotated[str, Field(pattern=r"^[0-9]{1,16}$")]


class ProjectName(Settings):
    title: str = Field(max_length=80)


class ChannelName(ProjectName):
    project: Key


class NewTask(Settings):
    run: Key
    title: str = Field(max_length=140)
    body: str | None = Field(default=None, max_length=1600)
    agent: Key | None = None


class MoveTask(Settings):
    id: Key
    run: Key
    revision: int = Field(ge=1)
    state: State


class NewQuestion(Settings):
    run: Key
    agent: Key
    key: Key
    title: str = Field(max_length=140)
    body: str = Field(max_length=1600)


class AnswerQuestion(Settings):
    run: Key
    id: Key
    revision: int = Field(ge=1)
    answer: str = Field(max_length=1600)


class AgentUpdate(Settings):
    run: Key
    agent: Key
    title: str = Field(max_length=140)
    role: str = Field(default="Агент", max_length=80)
    state: State
    note: str | None = Field(default=None, max_length=500)


class TokenUsage(Settings):
    """Subsets are included. Activity uses cumulative counts, traces use one reply."""
    input_tokens: Count
    output_tokens: Count
    cached_input_tokens: Count | None = None
    reasoning_output_tokens: Count | None = None

    @model_validator(mode="after")
    def subsets(self):
        if (self.cached_input_tokens or 0) > self.input_tokens or (self.reasoning_output_tokens or 0) > self.output_tokens:
            raise ValueError("Token subset exceeds total")
        return self


class ActivityEvent(Settings):
    """Only public status updates and visible replies belong in this log."""
    run: Key
    execution: Key
    agent: Key
    parent: Key | None = None
    task_id: Key | None = None
    title: str = Field(max_length=140)
    role: str | None = Field(default=None, max_length=80)
    model: str | None = Field(default=None, max_length=100)
    seq: Count
    ts: int | None = Field(default=None, ge=0, le=253402300799999)
    state: State
    kind: Literal["status", "progress", "final"]
    # Leading indentation distinguishes a Markdown example from a live marker.
    text: Annotated[str, StringConstraints(strip_whitespace=False, pattern=r"\S", max_length=8000)] | None = None
    usage: TokenUsage | None = None

    @model_validator(mode="after")
    def lifecycle(self):
        if self.task_id is not None and (self.parent is not None or self.seq != 0):
            raise ValueError("Only a root's first event can bind a task")
        if self.kind == "final" and self.state in {"queued", "working"}:
            raise ValueError("A final response must close its execution")
        return self


_PRIVATE_PATH = re.compile(
    r"(?i)(?:^|[/._ -])(?:private|secrets?|credentials?|tokens?|passwords?|keys?|api[_-]?key|env|"
    r"id_(?:rsa|ed25519|ecdsa|dsa)|cookies?|pem|p12|pfx|session|sqlite3?|db)(?:$|[/._ -])"
)
_SENSITIVE = re.compile(
    r"(?i)\b(?:bearer\s+|sk-[\w-]{8}|gh[pousr]_[\w-]{12})|"
    r"(?:password|token|secret|api[_-]?key|cookie|authorization)[\"']?\s*[:=]|"
    r"(?<![\w.])@[\w.-]{2,}|[\w.%+-]+@[\w.-]+\.[\w-]+|"
    r"[\x00-\x1f\x7f-\x9f]|https?://|(?:^|\s)(?:[A-Z]:[\\/]|~?/|\.\.?/)|[{}]"
)


def _public_metadata(value: str) -> str:
    if _SENSITIVE.search(value):
        raise ValueError("Expected public metadata")
    return value


def _public_path(path: str) -> str:
    parts = path.split("/")
    if (".." in path or _PRIVATE_PATH.search(path)
            or any(not re.fullmatch(r"[\w@()+,-][\w .@()+,-]*", p) or p.endswith((" ", ".")) for p in parts)):
        raise ValueError("Expected a public project-relative file path")
    return _public_metadata(path)


TraceKey = Annotated[Key, AfterValidator(_public_metadata)]
PublicPath = Annotated[str, Field(max_length=300), AfterValidator(_public_path)]
Label = Annotated[str, Field(max_length=160), AfterValidator(_public_metadata)]


class TraceEvent(Settings):
    span_id: TraceKey
    ts: int = Field(ge=0, le=253402300799999)


class ToolStart(TraceEvent):
    kind: Literal["tool.start"]
    tool: TraceKey
    label: Label | None = None


class ToolResult(TraceEvent):
    kind: Literal["tool.result"]
    outcome: Literal["received", "ok", "error", "cancelled", "denied"]
    duration_ms: Count | None = None
    exit_code: int | None = Field(default=None, ge=-(2**53 - 1), le=2**53 - 1)
    label: Label | None = None


class AgentLink(TraceEvent):
    kind: Literal["agent.link"]
    relation: Literal["spawn", "message"]
    target: TraceKey
    target_execution: TraceKey | None = None


class PatchEnd(TraceEvent):
    kind: Literal["patch.end"]
    outcome: Literal["ok", "error"]
    files: list[PublicPath] = Field(max_length=24)
    hidden_files: Count | None = None


class ModelUsage(TraceEvent):
    kind: Literal["model.usage"]
    usage: TokenUsage
    model: Annotated[str, Field(max_length=100), AfterValidator(_public_metadata)] | None = None


class ContextCompacted(TraceEvent):
    kind: Literal["context.compacted"]


TraceItem = Annotated[
    ToolStart | ToolResult | AgentLink | PatchEnd | ModelUsage | ContextCompacted, Field(discriminator="kind")
]


class TraceBatch(Settings):
    run: TraceKey
    execution: TraceKey
    events: list[TraceItem] = Field(min_length=1, max_length=128)


class Message(Settings):
    run: Key
    author: Key = "Вы"
    agent: Key | None = None
    text: str = Field(max_length=4000)


class IActivityJournal(Protocol):
    async def record_activity(self, data: ActivityEvent) -> dict: ...
    async def activity(self, run: str | None, agent: str | None, parent: str | None,
                       before: str | None, execution: str | None) -> dict: ...
    async def activity_events(self, run: str, execution: str, before: str | None, *, steps: bool = False) -> dict: ...
    async def record_trace(self, data: TraceBatch) -> dict: ...
    async def traces(self, run: str, execution: str, before: str | None, known: int | None) -> dict: ...


class IWorkspace(IActivityJournal, Protocol):
    """Persistence is only accessible through fixed operations, never arbitrary queries."""

    def lifetime(self) -> AbstractAsyncContextManager: ...
    async def page(self, after: str | None = None, *, board_only: bool = False) -> dict | None: ...
    async def project(self, data: ProjectName) -> dict: ...
    async def channel(self, data: ChannelName) -> dict: ...
    async def task(self, data: NewTask) -> dict: ...
    async def move(self, data: MoveTask) -> dict: ...
    async def question(self, data: NewQuestion) -> dict: ...
    async def answer(self, data: AnswerQuestion) -> dict: ...
    async def update(self, data: AgentUpdate) -> dict: ...
    async def messages(self, run: str) -> list[dict]: ...
    async def post(self, data: Message) -> dict: ...


class WorkspaceAgents(AgentFrame):
    cards: list[DetailedAgent]


class WorkspaceReader:
    """Keep notes, discussions, events, task bodies and write methods out of Codex."""

    def __init__(self, workspace: IWorkspace):
        self._workspace = workspace

    async def snapshot(self) -> Workspace:
        return Workspace.model_validate(await self._workspace.page())

    async def screen(self) -> AgentFrame:
        return WorkspaceAgents.model_validate(await self._workspace.page())


class ActivityHistory:
    """Fetch one agent's executions independently of the wider workspace snapshot."""

    def __init__(self, journal: IActivityJournal):
        self.journal = journal

    async def recent(self, run: str, agent: str) -> list[RecentRun]:
        page = await self.journal.activity(run, agent, None, None, None)
        if not isinstance(page.get("items"), list):
            raise ProviderError("Invalid activity history")
        jobs = [ExecutionHead.model_validate(row) for row in page["items"]]
        if any((job.run, job.agent) != (run, agent) for job in jobs):
            raise ProviderError("Unexpected agent in activity history")
        return [RecentRun.from_activity(job) for job in jobs]


class WorkspaceBacklog:
    def __init__(self, workspace: IWorkspace):
        self._workspace = workspace

    async def enqueue(self, draft: TaskDraft) -> None:
        line = " ".join(draft.text.split())
        title = line if len(line) <= 140 else line[:139] + "…"
        await self._workspace.task(NewTask(run=draft.run, title=title, body=draft.text if draft.text != title else None))


def activity_routes(journal: Callable[[], IActivityJournal]) -> APIRouter:
    """Share the exact same typed activity endpoints across transports."""
    routes = APIRouter()

    @routes.post("/activity")
    async def record_activity(data: ActivityEvent):
        return await journal().record_activity(data)

    @routes.get("/activity")
    async def activity(run: Key | None = None, agent: Key | None = None, parent: Key | None = None,
                       before: ActivityCursor | None = None, execution: Key | None = None):
        if execution and not run:
            raise HTTPException(422, "Для поиска запуска укажите канал.")
        return await journal().activity(run, agent, parent, before, execution)

    @routes.get("/activity/events")
    async def activity_events(run: Key, execution: Key, before: EventCursor | None = None, steps: bool = False):
        return await journal().activity_events(run, execution, before, steps=steps)

    @routes.post("/traces")
    async def record_trace(data: TraceBatch):
        return await journal().record_trace(data)

    @routes.get("/traces")
    async def traces(run: Key, execution: Key, before: ActivityCursor | None = None, known: Count | None = None):
        return await journal().traces(run, execution, before, known)

    return routes


def install_workspace(app: FastAPI, token: str):
    def allowed(request: Request):
        if app.state.workspace is None and app.state.collaboration is None:
            raise HTTPException(404)
        if request.headers.get("x-voice-token") != token:
            raise HTTPException(403)

        if app.state.collaboration is not None and request.method == "POST" and not request.headers.get("origin"):
            raise HTTPException(403)

    def native():
        if app.state.workspace is None:
            raise HTTPException(404)
        return app.state.workspace

    def archive():
        if app.state.collaboration is None:
            raise HTTPException(404)
        return app.state.collaboration

    def editor():
        return app.state.collaboration or native()

    routes = APIRouter(prefix="/api/workspace", dependencies=[Depends(allowed)])

    @routes.get("")
    async def page(after: str | None = None, scope: Literal["all", "board"] = "all"):
        current = await native().page(after, board_only=True) if scope == "board" else await native().page(after)
        return current if current is not None else Response(status_code=204)

    # File access runs in FastAPI's worker pool, never on the changefeed loop.
    @routes.get("/live-status")
    def live_status(project: Key | None = None):
        native()
        return app.state.live_status.snapshot(project)

    @routes.get("/live-status/summary")
    async def live_summary(project: str | None = Query(None, min_length=1, max_length=80),
                           run: Key | None = None, agent: Key | None = None, titles: bool = False):
        # The plugin only receives a compact projection. No task/answer bodies or trace events.
        store = native()
        snapshot = await store.page()
        limits = await asyncio.to_thread(app.state.live_status.limits.snapshot)
        return summarize(snapshot, limits, project=project, run=run, agent=agent, titles=titles)

    @routes.post("/projects", status_code=201)
    async def project(data: ProjectName):
        return await editor().project(data)

    @routes.post("/channels", status_code=201)
    async def channel(data: ChannelName):
        return await editor().channel(data)

    @routes.post("/tasks", status_code=201)
    async def task(data: NewTask):
        return await editor().task(data)

    @routes.post("/tasks/move")
    async def move(data: MoveTask):
        return await native().move(data)

    @routes.post("/questions", status_code=201)
    async def question(data: NewQuestion):
        return await native().question(data)

    @routes.post("/questions/answer")
    async def answer(data: AnswerQuestion, request: Request):
        # app.local_only already validates the loopback host and any supplied Origin.
        # Unlike the local agent routes, dashboard answers always require Origin.
        if not request.headers.get("origin"):
            raise HTTPException(403)
        return await native().answer(data)

    @routes.post("/agents")
    async def update(data: AgentUpdate):
        return await native().update(data)

    @routes.get("/messages")
    async def messages(run: Key):
        return await editor().messages(run)

    @routes.post("/messages", status_code=201)
    async def post(data: Message):
        return await editor().post(data)

    @routes.get("/monitors")
    async def monitors(response: Response, run: Key | None = None):
        response.headers["Cache-Control"] = "no-store"
        return await archive().monitors(run)

    @routes.get("/executions")
    async def executions(run: Key | None = None, before: str | None = None):
        return await archive().executions(run, before)

    @routes.get("/reports")
    async def reports(run: Key, agent: Key, before: Key | None = None):
        return await archive().reports(run, agent, before)

    def journal():
        if app.state.journal is None:
            raise HTTPException(404)
        return app.state.journal

    routes.include_router(activity_routes(journal))
    app.include_router(routes)
