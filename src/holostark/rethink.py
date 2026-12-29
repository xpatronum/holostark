"""Native HoloStark persistence, with a shared RethinkDB changefeed per console."""
import asyncio
import logging
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from filelock import AsyncFileLock
from rethinkdb import RethinkDB

from .config import RethinkSettings
from .errors import Conflict, ProviderError
from .rethink_activity import EVENTS, RUNS, ActivityLog
from .rethink_trace import TRACES, TraceLog
from .workspace import (
    ActivityEvent,
    AgentUpdate,
    AnswerQuestion,
    ChannelName,
    Message,
    MoveTask,
    NewQuestion,
    NewTask,
    ProjectName,
    TraceBatch,
)

r = RethinkDB()
r.set_loop_type("asyncio")
_DB_ERRORS = (r.ReqlError, OSError, TimeoutError)
_TABLES = ("projects", "agents", "tasks", "messages", RUNS)
_UNAVAILABLE = "Нет связи с RethinkDB. Проверьте контейнер и порт доски."
log = logging.getLogger("uvicorn.error")


class RethinkWorkspace:
    """Each channel belongs to one project. Edits are atomic within one document."""

    def __init__(self, settings: RethinkSettings):
        self.settings = settings
        self.ready = False
        self.changed = asyncio.Event()
        self.board_changed = asyncio.Event()
        self.lock = asyncio.Lock()
        self.revision = uuid4().hex
        self.board_revision = self.revision
        self.cached = None
        self.log = ActivityLog(r)
        self.trace_log = TraceLog(self.log)

    async def _connect(self):
        return await r.connect(host="127.0.0.1", port=self.settings.port, db=self.settings.database, timeout=3)

    async def _prepare(self, conn):
        # Concurrent, short-lived consoles can both see a missing table. A
        # cancelled table_create can also finish after its connection closes.
        path = Path.home() / ".cache/holostark" / f"board-{self.settings.port}-{self.settings.database}.lock"
        async with AsyncFileLock(path, timeout=25):
            setup = asyncio.create_task(asyncio.wait_for(self._ensure_schema(conn), 25))
            try:
                await asyncio.shield(setup)
            except asyncio.CancelledError:
                await asyncio.gather(setup, return_exceptions=True)
                raise

    async def _ensure_schema(self, conn):
        db = r.db(self.settings.database)
        if self.settings.database not in await r.db_list().run(conn):
            await r.db_create(self.settings.database).run(conn)
        tables = await db.table_list().run(conn)
        for table in (*_TABLES, EVENTS, TRACES):
            if table not in tables:
                await db.table_create(table).run(conn)
        messages = db.table("messages")
        if "channel_order" not in await messages.index_list().run(conn):
            await messages.index_create("channel_order", lambda row: [row["run"], row["ts"], row["id"]]).run(conn)
        await messages.index_wait("channel_order").run(conn)
        await self.log.prepare(conn)
        await self.trace_log.prepare(conn)

    def _invalidate(self, *, activity=False):
        self.revision = uuid4().hex
        if not activity:
            # A token sample should not wake the task and discussion workers.
            self.board_revision = self.revision
            self.board_changed.set()
            self.board_changed = asyncio.Event()
        if activity and self.cached is not None:
            # A stream of agent updates must not rescan all tasks and history.
            self.cached = {**self.cached, **self.log.view.snapshot(), "revision": self.revision}
        else:
            self.cached = None
        self.changed.set()
        self.changed = asyncio.Event()

    async def _consume(self, feed, activity):
        async for change in feed:
            if "error" in change:
                break
            if not activity or self.log.view.apply(change):
                self._invalidate(activity=activity)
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
                            activity = table == RUNS
                            feed = await r.table(table).changes(
                                include_states=True, include_initial=activity, squash=False if activity else 0.1
                            ).run(conn)
                            async for change in feed:
                                if change.get("state") == "ready":
                                    break
                                if activity and "new_val" in change:
                                    self.log.view.apply(change)
                            else:
                                raise ConnectionError("Board feed unavailable")
                            feeds.append((feed, activity))
                    readers = [asyncio.create_task(self._consume(*pair)) for pair in feeds]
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
            except (*_DB_ERRORS, ProviderError) as exc:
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

    async def page(self, after: str | None = None, *, board_only=False) -> dict | None:
        version = self.board_revision if board_only else self.revision
        if self.ready and after == version:
            try:
                signal = self.board_changed if board_only else self.changed
                await asyncio.wait_for(signal.wait(), 15)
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
                    "board_revision": self.board_revision,
                    "supports_traces": True,
                }).run(conn)
                result.update(self.log.view.snapshot())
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
        asking = "question_key" in fields

        def apply(old):
            now = r.now().to_epoch_time().mul(1000).floor()
            stamp = r.branch(old["ts"].default(0) >= now, old["ts"] + 1, now)
            row = old.default({"id": key}).merge(fields, {"ts": stamp, "revision": old["revision"].default(0) + 1})
            event = row.pluck("run", "agent", "callsign", "title", "state", "ts", "note").merge({"kind": table})
            updated = row.merge({"history": old["history"].default([]).prepend(event).limit(24)})
            if asking:
                # Retries must never reset a user's answer or a closed question.
                return r.branch(old.eq(None), updated, old)
            if revision is not None:
                matches = old["revision"].default(0).eq(revision) & old["run"].default("").eq(fields["run"])
                question = old.has_fields("question_key").default(False)
                state = old["state"].default("")
                if "answer" in fields:
                    matches &= question & state.eq("blocked") & ~old.has_fields("answer").default(False)
                elif fields["state"] in {"done", "stopped"}:
                    matches &= ~question | state.eq("blocked") | state.eq("working")
                else:
                    matches &= ~question
                return r.branch(matches, updated, old)
            return updated

        # An agent may repeat an existing question on every board update. Avoid
        # waking the changefeed again for an unchanged, idempotent retry.
        async with self._connection(write=not asking) as conn:
            result = await r.table(table).get(key).replace(apply, return_changes="always" if asking else True).run(conn)
            if asking and result["inserted"]:
                self._invalidate()
            if result["errors"]:
                raise ProviderError("Не удалось записать изменение доски.")
            if not result.get("changes"):
                raise Conflict("Задача изменилась. Проверьте её текущее состояние.")
            row = result["changes"][0]["new_val"]
            if asking and any(row.get(k) != v for k, v in fields.items() if k != "state"):
                raise Conflict("Этот ключ уже занят другим вопросом.")
            row.pop("history")
            return row

    async def task(self, data: NewTask):
        await self._channel_exists(data.run)
        return await self._record("tasks", uuid4().hex, dict(data.model_dump(), state="queued"))

    async def move(self, data: MoveTask):
        return await self._record("tasks", data.id, {"run": data.run, "state": data.state}, revision=data.revision)

    async def question(self, data: NewQuestion):
        await self._channel_exists(data.run)
        key = "q-" + sha256(f"{data.run}\0{data.key}".encode()).hexdigest()
        fields = dict(data.model_dump(exclude={"key"}), question_key=data.key, state="blocked")
        return await self._record("tasks", key, fields)

    async def answer(self, data: AnswerQuestion):
        fields = {"run": data.run, "answer": data.answer, "state": "working"}
        return await self._record("tasks", data.id, fields, revision=data.revision)

    async def update(self, data: AgentUpdate):
        await self._channel_exists(data.run)
        return await self._record("agents", f"{data.run}:{data.agent}", dict(data.model_dump(), callsign=data.agent))

    async def record_activity(self, data: ActivityEvent):
        async with self._connection() as conn:
            return await self.log.append(conn, data)

    async def activity(self, run=None, agent=None, parent=None, before=None, execution=None):
        async with self._connection() as conn:
            return await self.log.history(conn, run, agent, parent, before, execution)

    async def activity_events(self, run, execution, before=None, *, steps=False):
        async with self._connection() as conn:
            return await self.log.messages(conn, run, execution, before, steps=steps)

    async def record_trace(self, data: TraceBatch):
        async with self._connection() as conn:
            return await self.trace_log.append(conn, data)

    async def traces(self, run, execution, before=None, known=None):
        async with self._connection() as conn:
            return await self.trace_log.history(conn, run, execution, before, known)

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
