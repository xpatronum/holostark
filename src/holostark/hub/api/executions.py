"""Public, bounded execution summaries. No prompts, message bodies or raw tool output."""

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.holostark.hub.api.schemas import Count, DiscoveryCounts, Identifier, NextSteps
from src.holostark.hub.storing.executions import list_executions, save_execution
from src.holostark.hub.storing.projects import Catalogue
from src.holostark.hub.storing.rethink import r

Timestamp = Annotated[int, Field(strict=True, gt=0, le=8640000000000000)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Schedule(StrictModel):
    schedule_id: Identifier
    interval_seconds: Annotated[int, Field(gt=0, le=31536000)]
    timeout_seconds: Annotated[int, Field(gt=0, le=31536000)]
    ends_at_ms: Timestamp | None = None


class Execution(StrictModel):
    run: Identifier
    agent: Identifier
    execution_id: Identifier
    parent_execution_id: Identifier | None = None
    mode: Literal["live", "audit", "codex", "hermes"]
    state: Literal["working", "blocked", "done", "stopped"]
    started_ms: Timestamp
    updated_ms: Timestamp
    schedule: Schedule | None = None
    discovery: DiscoveryCounts | None = None
    verified: bool = False
    input_tokens: Count | None = None
    output_tokens: Count | None = None
    tool_calls: Count | None = None
    reasons: list[Identifier] = Field(default_factory=list, max_length=20)
    next_steps: NextSteps = Field(default_factory=list)

    @model_validator(mode="after")
    def check_execution(self):
        if self.next_steps and (self.mode not in {"live", "audit"} or self.state == "working"):
            raise ValueError("Next steps require a finished check")
        if self.updated_ms < self.started_ms:
            raise ValueError("Invalid execution interval")
        return self


def router(store, execution_type=Execution) -> APIRouter:
    routes = APIRouter(prefix="/api/executions", tags=["executions"])

    @routes.post("")
    async def publish(item: execution_type):
        async with asyncio.timeout(6), await store.connect() as conn:
            payload = item.model_dump(exclude_none=True, by_alias=True)
            if not item.next_steps:
                payload.pop("next_steps")
            return {"updated": await save_execution(conn, payload)}

    @routes.get("")
    async def recent(
        run: Identifier | None = None,
        agent: Identifier | None = None,
        project: Identifier | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        before: Annotated[str, Query(pattern=r"^[0-9]{1,16}:[a-f0-9]{64}$")] | None = None,
    ):
        if agent and not run:
            raise HTTPException(422, "An agent filter needs a channel")
        cursor = None
        if before:
            ts, key = before.split(":")
            cursor = (int(ts), key)
        async with asyncio.timeout(6), await store.connect() as conn:
            if run:
                rows = await list_executions(conn, run, limit + 1, cursor, agent=agent)
            else:
                upper = list(cursor) if cursor else r.maxval
                query = (
                    r.table("executions")
                    .between(r.minval, upper, index="timeline")
                    .order_by(index=r.desc("timeline"))
                )
                if project:
                    catalog = await Catalogue.read(conn)
                    keys = [key for key, value in catalog.sessions.items() if value["project"] == project]
                    query = query.filter(lambda row: r.expr(keys).contains(row["run"]))
                rows = await query.limit(limit + 1).coerce_to("array").run(conn)
        next_page = None
        if len(rows) > limit:
            last = rows[limit - 1]
            next_page = f"{last['started_ms']}:{last['id']}"
        return {"items": rows[:limit], "next": next_page}

    return routes
