"""Console-only workspace API. The harness receives a separate, projected reader."""
from contextlib import AbstractAsyncContextManager
from typing import Annotated, Literal, Protocol

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from pydantic import Field

from .board import TaskDraft, Workspace
from .config import Settings

Key = Annotated[str, Field(pattern=r"^[\w][\w.-]{0,79}$")]
State = Literal["queued", "working", "blocked", "done", "stopped"]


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


class AgentUpdate(Settings):
    run: Key
    agent: Key
    title: str = Field(max_length=140)
    role: str = Field(default="Агент", max_length=80)
    state: State
    note: str | None = Field(default=None, max_length=500)


class Message(Settings):
    run: Key
    author: Key = "Вы"
    agent: Key | None = None
    text: str = Field(max_length=4000)


class IWorkspace(Protocol):
    """Persistence is only accessible through fixed operations, never arbitrary queries."""

    def lifetime(self) -> AbstractAsyncContextManager: ...
    async def page(self, after: str | None = None) -> dict | None: ...
    async def project(self, data: ProjectName) -> dict: ...
    async def channel(self, data: ChannelName) -> dict: ...
    async def task(self, data: NewTask) -> dict: ...
    async def move(self, data: MoveTask) -> dict: ...
    async def update(self, data: AgentUpdate) -> dict: ...
    async def messages(self, run: str) -> list[dict]: ...
    async def post(self, data: Message) -> dict: ...


class WorkspaceReader:
    """Keep notes, discussions, events, task bodies and write methods out of Codex."""

    def __init__(self, workspace: IWorkspace):
        self._workspace = workspace

    async def snapshot(self) -> Workspace:
        return Workspace.model_validate(await self._workspace.page())


class WorkspaceBacklog:
    def __init__(self, workspace: IWorkspace):
        self._workspace = workspace

    async def enqueue(self, draft: TaskDraft) -> None:
        line = " ".join(draft.text.split())
        title = line if len(line) <= 140 else line[:139] + "…"
        await self._workspace.task(NewTask(run=draft.run, title=title, body=draft.text if draft.text != title else None))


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
    async def page(after: str | None = None):
        current = await native().page(after)
        return current if current is not None else Response(status_code=204)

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

    app.include_router(routes)
