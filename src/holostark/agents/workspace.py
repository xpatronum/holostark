"""One worker's view of a workspace channel. Messages and tasks require a live receipt."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, Protocol, TypeVar
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..errors import AgentError, Conflict, ProviderError
from ..hub.api.schemas import TASK_PAGE_SIZE, Identifier, TaskView
from .catalog import identifier


class IAgentWorkspace(Protocol):
    """Workspace transport. No payload means GET. Leave retries to the operation owner."""

    async def request_json(
        self,
        endpoint: str,
        payload: dict | None = None,
        *,
        params: dict | None = None,
        expected: type | tuple[type, ...] = dict,
    ) -> dict | list: ...


def local_workspace() -> IAgentWorkspace:
    """Use the same Unix socket as the CLI. No connection is opened until a request."""
    from ..board import HoloStarClient
    from ..hub.cli import address

    return HoloStarClient(0, socket=str(address()))


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, hide_input_in_errors=True)
    id: Identifier
    run: Identifier


class AgentMessage(_Record):
    """A public comment. An empty agent means the entire channel."""

    agent: str
    author: str
    text: str = Field(repr=False)
    ts: int


class AgentTask(_Record):
    """Snapshot of an assignment. The body preserves long or multiline instructions."""

    agent: Identifier | None
    owner: Identifier | None
    created_by: Identifier | None
    created_ts: int | None = None
    state: Literal["queued", "working", "done", "blocked"]
    title: str = Field(repr=False)
    body: str = Field(repr=False)
    result: str = Field(repr=False)
    tracking: bool = False
    ts: int | None = None


Record = TypeVar("Record", bound=_Record)


class _QueuePage(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    items: list[dict] = Field(max_length=TASK_PAGE_SIZE)
    more: bool


def _text(value: str, limit: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or "\0" in value:
        raise AgentError(f"Use 1–{limit} characters of workspace text.")
    return value.strip()


@dataclass(frozen=True)
class AgentChannel:
    """Bind the identity and lifetime once, before handing control to user code."""

    run: str
    agent: str
    client: IAgentWorkspace = field(repr=False)
    require_active: Callable[[], None] = field(repr=False)

    async def read(self, endpoint: str, model: type[Record], **filters) -> tuple[list[Record], bool]:
        self.require_active()
        params = {"run": self.run, "agent": self.agent, **filters}
        # Older hubs ignore the view and return a complete list, even at a page boundary.
        expected = (list, dict) if endpoint == "tasks" else list
        more = False
        try:
            rows = await self.client.request_json(endpoint, params=params, expected=expected)
            if isinstance(rows, dict):
                page = _QueuePage.model_validate(rows)
                rows, more = page.items, page.more
            items = [model.model_validate(row) for row in rows]
        except (ProviderError, ValidationError) as exc:
            raise AgentError("Cannot read the workspace. Check the service and channel.") from exc
        if any(item.run != self.run for item in items):
            raise AgentError("Unexpected workspace channel.")
        return items, more

    async def post(self, endpoint: str, model: type[Record], **fields) -> Record:
        self.require_active()
        try:
            data = await self.client.request_json(endpoint, {"run": self.run, **fields})
            item = model.model_validate(data)
        except Conflict as exc:
            raise AgentError("Task state changed. Check the queue before continuing.") from exc
        except (ProviderError, ValidationError) as exc:
            raise AgentError("Workspace write unconfirmed. Check the board before retrying.") from exc
        if item.run != self.run:
            raise AgentError("Unexpected workspace channel.")
        return item

    async def messages(self, limit: int, before: str | None) -> list[AgentMessage]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise AgentError("Choose a message limit between 1 and 100.")
        cursor = {} if before is None else {"before": identifier(before)}
        page, _ = await self.read("messages", AgentMessage, limit=limit, **cursor)
        if any(post.agent not in ("", self.agent) and post.author != self.agent for post in page):
            raise AgentError("Unexpected message recipient.")
        return page

    async def send(self, to: str | None, text: str) -> AgentMessage:
        recipient = identifier(to) if to is not None else None
        text = _text(text, 8000)
        post = await self.post("messages", AgentMessage, author=self.agent, agent=recipient, text=text)
        if (post.author, post.agent, post.text) != (self.agent, recipient or "", text):
            raise AgentError("Unexpected message receipt. Check the board before retrying.")
        return post


@dataclass(frozen=True)
class TaskQueue:
    """The assignment queue for one active pass. Claims are atomic on the server."""

    _channel: AgentChannel

    async def assign(self, agent: str, task: str) -> AgentTask:
        from ..board import task_title

        agent = identifier(agent)
        task = _text(task, 4000)
        title = task_title(task)
        channel = self._channel
        body = task if task != title else ""
        item = await channel.post(
            "tasks", AgentTask, agent=agent, created_by=channel.agent, title=title, body=body
        )
        if (item.agent, item.created_by, item.state, item.owner) != (
            agent,
            channel.agent,
            "queued",
            None,
        ) or (item.title, item.body) != (title, body):
            raise AgentError("Unexpected assignment receipt. Check the board before retrying.")
        return item

    async def _queue(self, view: TaskView) -> list[AgentTask]:
        items: list[AgentTask] = []
        cursor: tuple[int, str] | None = None
        while True:
            params = {"after_ts": cursor[0], "after_id": cursor[1]} if cursor else {}
            page, more = await self._channel.read("tasks", AgentTask, view=view, **params)
            if cursor is None and not more:
                return page
            if not page and more:
                raise AgentError("Missing workspace task cursor.")
            for task in page:
                if task.created_ts is None:
                    raise AgentError("Missing workspace task cursor.")
                key = (task.created_ts, task.id)
                if cursor is not None and key <= cursor:
                    raise AgentError("Workspace task page did not advance.")
                cursor = key
            items.extend(page)
            if not more:
                return items

    async def pending(self) -> list[AgentTask]:
        """Oldest first. Exclude open work, role matches and previous executions."""
        items = await self._queue("pending")
        return [
            task
            for task in items
            if task.agent == self._channel.agent
            and task.state == "queued"
            and task.owner is None
            and not task.tracking
        ]

    async def owned(self) -> list[AgentTask]:
        """Find unfinished claims after a restart. Automatic status entries are not claims."""
        items = await self._queue("owned")
        return [
            task
            for task in items
            if task.owner == self._channel.agent and task.state in ("working", "blocked") and not task.tracking
        ]

    async def claim(self, task_id: str) -> AgentTask:
        return await self._change(task_id, "claim", "working")

    async def claim_delivery(self, task: AgentTask) -> AgentTask | None:
        """Claim this version only. A changed assignment has already been handled."""
        if task.ts is None or (task.run, task.agent) != (self._channel.run, self._channel.agent):
            raise AgentError("Missing or invalid assignment version.")
        token = uuid4().hex
        for attempt in range(2):
            try:
                return await self._change(task.id, "claim", "working", expected_ts=task.ts, claim_id=token)
            except AgentError as error:
                if isinstance(error.__cause__, Conflict):
                    return None
                if attempt or not isinstance(error.__cause__, ProviderError):
                    raise

    async def done(self, task_id: str, result: str) -> AgentTask:
        return await self._change(task_id, "done", "done", _text(result, 4000))

    async def blocked(self, task_id: str, result: str) -> AgentTask:
        return await self._change(task_id, "blocked", "blocked", _text(result, 4000))

    async def release(self, task_id: str) -> AgentTask:
        return await self._change(task_id, "release", "queued")

    async def _change(self, task_id: str, action: str, state: str, result: str = "", **guard) -> AgentTask:
        channel = self._channel
        endpoint = f"tasks/{identifier(task_id)}/{action}"
        item = await channel.post(endpoint, AgentTask, agent=channel.agent, result=result, **guard)
        if guard and (item.agent != channel.agent or item.tracking):
            raise AgentError("Unexpected assignment owner.")
        owner = None if action == "release" else channel.agent
        if (item.id, item.state, item.owner, item.result) != (task_id, state, owner, result):
            raise AgentError("Unexpected task receipt. Check the board before retrying.")
        return item
