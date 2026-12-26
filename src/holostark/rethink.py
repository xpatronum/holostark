"""Native HoloStark persistence, with a shared RethinkDB changefeed per console."""
import asyncio
from contextlib import asynccontextmanager
import logging
from uuid import uuid4

from rethinkdb import RethinkDB

from .config import RethinkSettings
from .errors import Conflict, ProviderError
from .workspace import AgentUpdate, ChannelName, Message, MoveTask, NewTask, ProjectName

r = RethinkDB()
r.set_loop_type("asyncio")
_DB_ERRORS = (r.ReqlError, OSError, TimeoutError)
_TABLES = ("projects", "agents", "tasks", "messages")
_UNAVAILABLE = "Нет связи с RethinkDB. Проверьте контейнер и порт доски."
log = logging.getLogger("uvicorn.error")


class RethinkWorkspace:
    """Each channel belongs to one project. Edits are atomic within one document."""

    def __init__(self, settings: RethinkSettings):
        self.settings = settings
        self.ready = False
        self.changed = asyncio.Event()
        self.lock = asyncio.Lock()
        self.revision = uuid4().hex
        self.cached = None

    async def _connect(self):
        return await r.connect(host="127.0.0.1", port=self.settings.port, db=self.settings.database, timeout=3)

    async def _prepare(self, conn):
        db = r.db(self.settings.database)
        if self.settings.database not in await r.db_list().run(conn):
            await r.db_create(self.settings.database).run(conn)
        tables = await db.table_list().run(conn)
        for table in _TABLES:
            if table not in tables:
                await db.table_create(table).run(conn)
        messages = db.table("messages")
        if "channel_order" not in await messages.index_list().run(conn):
            await messages.index_create("channel_order", lambda row: [row["run"], row["ts"], row["id"]]).run(conn)
        await messages.index_wait("channel_order").run(conn)

    def _invalidate(self):
        self.cached = None
        self.revision = uuid4().hex
        self.changed.set()
        self.changed = asyncio.Event()

    async def _consume(self, feed):
        async for change in feed:
            if "error" in change:
                break
            self._invalidate()
        raise ConnectionError("Board feed closed")

    async def _watch(self):
        delay = 1
        while True:
            try:
                async with await self._connect() as conn:
                    async with asyncio.timeout(30):
                        await self._prepare(conn)
                        feeds = []
                        for table in _TABLES:
                            feed = await r.table(table).changes(include_states=True, squash=0.1).run(conn)
                            async for change in feed:
                                if change.get("state") == "ready":
                                    break
                            else:
                                raise ConnectionError("Board feed unavailable")
                            feeds.append(feed)
                    readers = [asyncio.create_task(self._consume(feed)) for feed in feeds]
                    delay = 1
                    self.ready = True
                    self._invalidate()
                    try:
                        await asyncio.gather(*readers)
                    finally:
                        self.ready = False
                        self._invalidate()
                        for reader in readers:
                            reader.cancel()
                        await asyncio.gather(*readers, return_exceptions=True)
            except _DB_ERRORS as exc:
                if delay == 1:
                    log.warning("HoloStark database unavailable (%s), reconnecting", type(exc).__name__)
                await asyncio.sleep(delay)
                delay = min(10, delay * 2)

    @asynccontextmanager
    async def lifetime(self):
        watcher = asyncio.create_task(self._watch(), name="holostar-changefeed")
        try:
            yield
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)

    @asynccontextmanager
    async def _connection(self, *, write=False):
        if not self.ready:
            raise ProviderError(_UNAVAILABLE)
        try:
            async with asyncio.timeout(6), await self._connect() as conn:
                yield conn
        except _DB_ERRORS:
            if write:
                raise ProviderError("Запись не подтверждена. Проверьте доску перед повтором.") from None
            raise ProviderError(_UNAVAILABLE) from None
        finally:
            if write:
                self._invalidate()

    async def page(self, after: str | None = None) -> dict | None:
        if self.ready and after == self.revision:
            try:
                await asyncio.wait_for(self.changed.wait(), 15)
            except TimeoutError:
                return None
        async with self.lock:
            if self.cached is not None:
                return self.cached
            revision = self.revision
            async with self._connection() as conn:
                agents, tasks = r.table("agents"), r.table("tasks")
                events = r.union(agents, tasks).concat_map(lambda row: row["history"])
                result = await r.expr({
                    "projects": r.table("projects").order_by("title").coerce_to("array"),
                    "cards": agents.without("history").order_by(r.desc("ts")).coerce_to("array"),
                    "tasks": tasks.without("history").order_by(r.desc("ts")).coerce_to("array"),
                    "events": events.order_by(r.desc("ts")).limit(150).coerce_to("array"),
                    "revision": revision,
                }).run(conn)
            if self.revision == revision:
                self.cached = result
            return result

    async def _channel_exists(self, run):
        page = await self.page()
        if not any(c["run"] == run for p in page["projects"] for c in p["chats"]):
            raise Conflict("Канал не найден. Обновите доску.")

    async def project(self, data: ProjectName):
        key = uuid4().hex
        row = {"id": key, "title": data.title, "chats": [{"run": key, "title": "Общий"}]}
        async with self._connection(write=True) as conn:
            result = await r.table("projects").insert(row).run(conn)
            if result["inserted"] != 1:
                raise Conflict("Проект не создан.")
        return row

    async def channel(self, data: ChannelName):
        item = {"run": uuid4().hex, "title": data.title}

        def append(project):
            duplicate = project["chats"].contains(lambda c: c["title"].downcase() == data.title.lower())
            return r.branch(duplicate, {}, {"chats": project["chats"].append(item)})

        async with self._connection(write=True) as conn:
            result = await r.table("projects").get(data.project).update(append).run(conn)
            if result["replaced"] != 1:
                raise Conflict("Проект не найден или такой канал уже есть.")
        return item

    async def _record(self, table, key, fields, *, revision=None):
        def apply(old):
            now = r.now().to_epoch_time().mul(1000).floor()
            stamp = r.branch(old["ts"].default(0) >= now, old["ts"] + 1, now)
            row = old.default({"id": key}).merge(fields, {"ts": stamp, "revision": old["revision"].default(0) + 1})
            event = row.pluck("run", "agent", "callsign", "title", "state", "ts", "note").merge({"kind": table})
            updated = row.merge({"history": old["history"].default([]).prepend(event).limit(24)})
            if revision is not None:
                matches = old["revision"].default(0).eq(revision) & old["run"].default("").eq(fields["run"])
                return r.branch(matches, updated, old)
            return updated

        async with self._connection(write=True) as conn:
            result = await r.table(table).get(key).replace(apply, return_changes=True).run(conn)
            if result["errors"]:
                raise ProviderError("Не удалось записать изменение доски.")
            if not result.get("changes"):
                raise Conflict("Задача изменилась. Проверьте её текущее состояние.")
            row = result["changes"][0]["new_val"]
            row.pop("history")
            return row

    async def task(self, data: NewTask):
        await self._channel_exists(data.run)
        return await self._record("tasks", uuid4().hex, dict(data.model_dump(), state="queued"))

    async def move(self, data: MoveTask):
        return await self._record("tasks", data.id, {"run": data.run, "state": data.state}, revision=data.revision)

    async def update(self, data: AgentUpdate):
        await self._channel_exists(data.run)
        return await self._record("agents", f"{data.run}:{data.agent}", dict(data.model_dump(), callsign=data.agent))

    async def messages(self, run: str) -> list[dict]:
        await self._channel_exists(run)
        async with self._connection() as conn:
            newest = await (r.table("messages")
                            .between([run, r.minval, r.minval], [run, r.maxval, r.maxval], index="channel_order")
                            .order_by(index=r.desc("channel_order")).limit(100).coerce_to("array").run(conn))
            return newest[::-1]

    async def post(self, data: Message) -> dict:
        await self._channel_exists(data.run)
        row = dict(data.model_dump(), id=uuid4().hex, ts=r.now().to_epoch_time().mul(1000).floor())
        async with self._connection(write=True) as conn:
            result = await r.table("messages").insert(row, return_changes=True).run(conn)
            if result["inserted"] != 1:
                raise ProviderError("Не удалось добавить сообщение.")
            return result["changes"][0]["new_val"]
