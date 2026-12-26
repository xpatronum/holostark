"""Card discussions. Reports are data, never executable HTML, JS or graph expressions."""

import asyncio
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from src.holostark.hub.api.schemas import Identifier
from src.holostark.hub.storing.rethink import agent_key, r

Name = Annotated[str, StringConstraints(min_length=1, max_length=50)]
Label = Annotated[str, StringConstraints(min_length=1, max_length=60)]
Value = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=-1e15, le=1e15)]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Series(Payload):
    name: Name
    values: list[Value] = Field(min_length=1, max_length=120)


class Chart(Payload):
    type: Literal["line", "bar"]
    labels: list[Label] = Field(min_length=1, max_length=120)
    series: list[Series] = Field(min_length=1, max_length=6)
    unit: str = Field(default="", max_length=24)

    @model_validator(mode="after")
    def consistent_series(self):
        if any(len(s.values) != len(self.labels) for s in self.series):
            raise ValueError("Для каждой метки нужно одно значение в каждой серии")
        if len({s.name for s in self.series}) != len(self.series):
            raise ValueError("У серий должны быть разные названия")
        return self


class Post(Payload):
    run: Identifier
    agent: Identifier
    author: str = Field(min_length=1, max_length=100)
    kind: Literal["comment", "report"]
    text: str = Field(default="", max_length=8000)
    title: str = Field(default="", max_length=140)
    math: str = Field(default="", max_length=2000)
    chart: Chart | None = None

    @model_validator(mode="after")
    def check_content(self):
        if self.kind == "comment":
            if not self.text or self.chart or self.title or self.math:
                raise ValueError("Для комментария нужен текст без вложений")
        elif not self.title or not (self.text or self.math or self.chart):
            raise ValueError("Укажите заголовок и добавьте текст, формулу или график")
        return self


def router(store) -> APIRouter:
    routes = APIRouter()

    @routes.post("/api/posts")
    async def publish(post: Post):
        key = agent_key(post.run, post.agent)
        async with asyncio.timeout(6), await store.connect() as conn:
            if not await store.table.get(key).ne(None).run(conn):
                raise HTTPException(404, "Карточка не найдена")
            entry = {
                **post.model_dump(),
                "id": uuid4().hex,
                "card": key,
                "ts": r.now().to_epoch_time().mul(1000).floor(),
            }
            result = await r.table("posts").insert(entry, return_changes=True).run(conn)
            if result["errors"]:
                raise HTTPException(503, "Не удалось сохранить запись")
            return result["changes"][0]["new_val"]

    @routes.get("/api/posts")
    async def thread(
        run: Identifier,
        agent: Identifier,
        before: Identifier | None = None,
        kind: Literal["report", "comment"] | None = None,
        limit: int = Query(50, ge=1, le=100),
    ):
        key = agent_key(run, agent)
        async with asyncio.timeout(6), await store.connect() as conn:
            upper = [key, r.maxval, r.maxval]
            if before:
                cursor = await r.table("posts").get(before).run(conn)
                if cursor is None or cursor["card"] != key:
                    raise HTTPException(400, "Неверная граница страницы")
                upper = [key, cursor["ts"], before]
            rows = (
                r.table("posts")
                .between([key, r.minval, r.minval], upper, index="card_order")
                .order_by(index=r.desc("card_order"))
            )
            if kind:
                rows = rows.filter({"kind": kind})
            return await rows.limit(limit).coerce_to("array").run(conn)

    return routes
