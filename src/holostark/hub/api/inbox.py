"""Send one durable delivery over the local workspace socket, then wait for the next read."""

import asyncio
import json

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict

from ..storing.inbox import acknowledge, next_event
from ..storing.rethink import DB_ERRORS, RethinkStore
from .schemas import Identifier


class Recipient(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run: Identifier
    agent: Identifier


async def stream(store: RethinkStore, run: str, agent: str, tables: tuple[str, ...]):
    # Subscribe before reading the backlog. A write during the read sets the latch.
    with store.inbox.subscribe(run, agent, tables) as changed:
        while store.ready:
            changed.clear()
            try:
                async with asyncio.timeout(6), await store.connect() as conn:
                    event = await next_event(conn, run, agent, tables)
            except DB_ERRORS:
                return
            if event:
                yield "data: " + json.dumps(event) + "\n\n"
                return
            while store.ready and not changed.is_set():
                try:
                    await asyncio.wait_for(changed.wait(), timeout=10)
                except TimeoutError:
                    yield ": keep-alive\n\n"


def router(store: RethinkStore) -> APIRouter:
    routes = APIRouter(prefix="/api/agent-events")

    @routes.get("")
    async def receive(run: Identifier, agent: Identifier, messages: bool = False, tasks: bool = False):
        tables = tuple(name for name, enabled in (("posts", messages), ("tasks", tasks)) if enabled)
        if not tables:
            raise HTTPException(400, "Select messages or tasks")
        return StreamingResponse(stream(store, run, agent, tables), media_type="text/event-stream")

    @routes.post("/{post_id}/ack")
    async def ack(post_id: Identifier, recipient: Recipient):
        async with asyncio.timeout(6), await store.connect() as conn:
            if not await acknowledge(conn, recipient.run, recipient.agent, post_id):
                raise HTTPException(404, "Message not found for this subscription")
        return {"id": post_id, **recipient.model_dump()}

    return routes
