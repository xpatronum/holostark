"""HTTP task lifecycle for a mission or a particular agent."""

import asyncio
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .schemas import TASK_PAGE_SIZE, EventID, Identifier, TaskView
from ..storing.tasks import (
    Action,
    TaskConflict,
    TaskNotFound,
    count_available,
    create_task,
    list_tasks,
    queue_page,
    transition,
)

Text = Annotated[str, StringConstraints(max_length=4000)]


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    run: Identifier
    title: Annotated[str, StringConstraints(min_length=1, max_length=140)]
    body: Text = ""
    agent: Identifier | None = None
    created_by: Identifier | None = None


class TaskAction(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    agent: Identifier
    result: Text = ""
    run: Identifier | None = None
    expected_ts: int | None = Field(default=None, ge=0, strict=True)
    claim_id: EventID | None = None


def router(store) -> APIRouter:
    routes = APIRouter(prefix="/api/tasks", tags=["tasks"])

    @asynccontextmanager
    async def connection():
        if not store.ready:
            raise HTTPException(503, "Waiting for RethinkDB changefeed")
        async with asyncio.timeout(6), await store.connect() as conn:
            yield conn

    @routes.get("")
    async def tasks(
        run: Identifier,
        agent: Identifier | None = None,
        view: TaskView | None = None,
        after_ts: Annotated[int | None, Query(ge=0, le=2**53 - 1)] = None,
        after_id: Identifier | None = None,
    ):
        if (after_ts is None) != (after_id is None) or (after_ts is not None and view is None):
            raise HTTPException(422, "A queue cursor requires view, after_ts and after_id")
        if view is not None:
            if agent is None:
                raise HTTPException(422, "A queue view requires an agent")
            cursor = (after_ts, after_id) if after_ts is not None and after_id is not None else None
            async with connection() as conn:
                rows = await queue_page(conn, run, agent, view, cursor, TASK_PAGE_SIZE + 1)
                return {"items": rows[:TASK_PAGE_SIZE], "more": len(rows) > TASK_PAGE_SIZE}
        async with connection() as conn:
            return await list_tasks(conn, run, agent)

    @routes.get("/available")
    async def available(run: Identifier, agent: Identifier):
        async with connection() as conn:
            return {"count": await count_available(conn, run, agent)}

    @routes.post("")
    async def create(task: TaskCreate):
        async with connection() as conn:
            return await create_task(conn, **task.model_dump())

    @routes.post("/{task_id}/{action}")
    async def change(task_id: Identifier, action: Action, payload: TaskAction):
        if payload.expected_ts is not None or payload.claim_id:
            if action != "claim" or not payload.run or payload.expected_ts is None or not payload.claim_id:
                raise HTTPException(422, "A guarded claim needs run, expected_ts and claim_id")
        try:
            async with connection() as conn:
                return await transition(conn, task_id, action, **payload.model_dump())
        except TaskNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except TaskConflict as exc:
            raise HTTPException(409, str(exc)) from exc

    return routes
