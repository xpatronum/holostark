"""Project and channel names are display metadata. Existing hooks keep their original run IDs."""

import asyncio
import re
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from src.holostark.hub.api.schemas import Identifier
from src.holostark.hub.storing.projects import (
    Catalogue,
    Selection,
    Workspace,
    project_id,
)
from src.holostark.hub.storing.rethink import agent_key, r


class Title(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=80)


class Channel(Title):
    project: Identifier


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    run: Identifier
    author: Identifier
    agent: Identifier | None = None
    text: str = Field(min_length=1, max_length=8000)


def router(store) -> APIRouter:
    routes = APIRouter()

    @asynccontextmanager
    async def connection():
        async with asyncio.timeout(8), await store.connect() as conn:
            yield conn

    @routes.get("/api/workspace")
    async def workspace(run: Identifier | None = None, project: Identifier | None = None, activity: bool = False):
        data = await Workspace(store).read(Selection(run, project))
        if activity:
            selected = set(data["runs"])
            data["supports_traces"] = True
            data["activity"] = [job for job in store.log.view.snapshot()["activity"] if job["run"] in selected]
        return data

    @routes.get("/api/people")
    async def people():
        return await Workspace(store).people()

    @routes.post("/api/projects")
    async def create_project(item: Title):
        key = re.sub(r"[^\w.-]+", "-", item.title).strip(".-").lower()[:60].rstrip(".-")
        if not key or project_id(key) != key:
            raise HTTPException(422, "Укажите название с буквами или цифрами без суффикса сессии.")
        async with connection() as conn:
            catalogue = await Catalogue.read(conn)
            if key in catalogue.projects or key in catalogue.sessions:
                raise HTTPException(409, "Такой проект уже есть.")
            record = {"id": key, "title": item.title}
            result = await r.table("projects").insert(record).run(conn)
            if result["errors"]:
                raise HTTPException(409, "Не удалось добавить проект.")
            return record

    @routes.post("/api/channels")
    async def create_channel(item: Channel):
        async with connection() as conn:
            catalogue = await Catalogue.read(conn)
            project = catalogue.projects.get(item.project)
            if not project:
                raise HTTPException(404, "Проект не найден.")
            if any(chat["title"].casefold() == item.title.casefold() for chat in project.chats):
                raise HTTPException(409, "В проекте уже есть такой канал.")
            run = item.project[:69] + "-" + uuid4().hex[:10]
            record = {
                "id": run,
                "project": item.project,
                "title": item.title,
                "ts": r.now().to_epoch_time().mul(1000).floor(),
            }
            result = await r.table("chats").insert(record).run(conn)
            if result["errors"]:
                raise HTTPException(409, "Не удалось добавить канал.")
            return {"run": run, "project": item.project, "title": item.title}

    @routes.post("/api/channels/{run}/title")
    async def rename_channel(run: Identifier, item: Title):
        async with connection() as conn:
            catalog = await Catalogue.read(conn)
            channel = catalog.sessions.get(run)
            if not channel:
                raise HTTPException(404, "Канал не найден.")
            for other in catalog.projects[channel["project"]].chats:
                if other["run"] != run and other["title"].casefold() == item.title.casefold():
                    raise HTTPException(409, "В проекте уже есть такой канал.")
            record = {"id": run, "project": channel["project"], "title": item.title, "ts": channel["ts"]}
            result = await r.table("chats").insert(record, conflict="update").run(conn)
            if result["errors"]:
                raise HTTPException(409, "Не удалось сохранить название.")
            return {"run": run, "title": item.title}

    @routes.post("/api/messages")
    async def send(item: Message):
        # Directed messages are the same comments visible on that agent's card.
        # An empty recipient is reserved for the team and cannot be a valid agent ID.
        async with connection() as conn:
            recipient = item.agent or ""
            key = agent_key(item.run, recipient)
            if recipient and not await store.table.get(key).ne(None).run(conn):
                raise HTTPException(404, "В этом канале нет такого агента.")
            if not recipient and item.run not in (await Catalogue.read(conn)).sessions:
                raise HTTPException(404, "Канал не найден.")
            entry = {
                "id": uuid4().hex,
                "card": key,
                "run": item.run,
                "agent": recipient,
                "author": item.author,
                "kind": "comment",
                "text": item.text,
                "ts": r.now().to_epoch_time().mul(1000).floor(),
            }
            result = await r.table("posts").insert(entry, return_changes=True).run(conn)
            if result["errors"]:
                raise HTTPException(503, "Не удалось сохранить сообщение.")
            return result["changes"][0]["new_val"]

    @routes.get("/api/messages")
    async def messages(
        run: Identifier,
        agent: Identifier | None = None,
        before: Identifier | None = None,
        limit: int = Query(50, ge=1, le=100),
    ):
        async with connection() as conn:
            upper = [run, r.maxval, r.maxval]
            if before:
                anchor = await r.table("posts").get(before).run(conn)
                if not anchor or anchor["run"] != run:
                    raise HTTPException(400, "Неверная граница страницы.")
                upper = [run, anchor["ts"], before]
            rows = (
                r.table("posts")
                .between([run, r.minval, r.minval], upper, index="channel_order")
                .order_by(index=r.desc("channel_order"))
                .filter({"kind": "comment"})
            )
            if agent:
                rows = rows.filter(
                    lambda row: r.expr(["", agent]).contains(row["agent"]) | (row["author"] == agent)
                )
            return await rows.limit(limit).coerce_to("array").run(conn)

    return routes
