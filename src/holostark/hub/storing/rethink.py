"""One atomic document per (run, agent), with a bounded journal and async feeds for statuses, threads and tasks."""

import asyncio
import hashlib
import logging
from contextlib import asynccontextmanager
from uuid import uuid4

from rethinkdb import RethinkDB

from ...board import WORKSPACE_RESPONSE_BYTES
from ...errors import ProviderError
from ..api.schemas import Status
from ..callsigns import roster
from ..settings import Settings
from .executions import AGENT_ORDER, ORDER, save_execution
from .inbox import INDEX, INDEXES, Inbox
from .tasks import (
    active_assignments,
    list_tasks,
    sync_agent_task,
)
from ...rethink_activity import EVENTS, RUNS, ActivityLog
from ...rethink_journal import RethinkJournal
from ...rethink_trace import TRACES

r = RethinkDB()
r.set_loop_type("asyncio")
logger = logging.getLogger(__name__)
LIMIT = 250
TABLES = ("agents", "tasks", "posts", "executions", "projects", "chats", RUNS)
DB_ERRORS = (r.ReqlError, OSError, TimeoutError)


def agent_key(run: str, agent: str) -> str:
    return hashlib.sha256(f"{run}:{agent}".encode()).hexdigest()


def snapshot(run: str, runs: list[str], documents: list[dict]) -> dict:
    cards, events = [], []
    # Older missions predate joined_ts. Entries in the bounded history are newest first.
    joined = {doc["agent"]: doc.get("joined_ts", (doc["history"] or [doc])[-1]["ts"]) for doc in documents}
    profiles = roster(joined, joined=joined)
    for doc in documents:
        identity = {"run": doc["run"], "agent": doc["agent"], **profiles[doc["agent"]]}
        current = {key: doc[key] for key in ("title", "state", "note", "ts")}
        # The execution log owns historical steps. Share only the latest with the live feed.
        if doc.get("scheduled"):
            current.update(scheduled=True, next_steps=doc.get("next_steps", []))
        card = {**identity, **current, "id": doc["event_id"]}
        invocation = doc.get("invocation")
        if invocation and invocation.get("mode") == "sdk":
            card["sdk_execution"] = invocation["execution_id"]
        cards.append(card)
        events.append(card)
        events.extend({**item, **identity} for item in doc["history"])
    cards.sort(key=lambda c: (c["ts"], c["id"]), reverse=True)
    events.sort(key=lambda e: (e["ts"], e["id"]), reverse=True)
    return {"run": run, "runs": runs, "cards": cards, "events": events[:LIMIT]}


class WorkspaceActivity(ActivityLog):
    """Workspace channels can be explicit or implicit in existing public records."""

    async def channel_exists(self, conn, run):
        explicit = r.table("projects").get(run).ne(None) | r.table("chats").get(run).ne(None)
        inferred = (r.table(name).get_all(run, index="run").is_empty().not_()
                    for name in ("agents", "tasks", "posts"))
        return await r.or_(explicit, *inferred).run(conn)


class RethinkStore(RethinkJournal):
    def __init__(self, settings: Settings):
        super().__init__(WorkspaceActivity(r), trace_page_bytes=WORKSPACE_RESPONSE_BYTES)
        self.settings = settings
        self.table = r.db(settings.database).table("agents")
        self.ready = False
        self.changed = asyncio.Event()
        self.inbox = Inbox()
        self.execution_version = uuid4().hex

    async def connect(self):
        cfg = self.settings
        return await r.connect(
            host=cfg.host, port=cfg.port, db=cfg.database, user=cfg.user, password=cfg.password, timeout=4
        )

    @asynccontextmanager
    async def _connection(self):
        async with asyncio.timeout(6), await self.connect() as conn:
            yield conn

    async def prepare(self, conn):
        name = self.settings.database
        if name not in await r.db_list().run(conn):
            await r.db_create(name).run(conn)
        db = r.db(name)
        present = await db.table_list().run(conn)
        for table_name in (*TABLES, EVENTS, TRACES):
            if table_name not in present:
                await db.table_create(table_name).run(conn)
            if table_name in {RUNS, EVENTS, TRACES}:
                continue
            table = db.table(table_name)
            indexes = await table.index_list().run(conn)
            if table_name in INDEXES and INDEX not in indexes:
                await table.index_create(INDEX, INDEXES[table_name]).run(conn)
            if table_name not in {"projects", "chats"} and "run" not in indexes:
                await table.index_create("run").run(conn)
            if table_name == "executions" and ORDER not in indexes:
                await table.index_create(ORDER, lambda row: [row["run"], row["started_ms"], row["id"]]).run(
                    conn
                )
            if table_name == "executions" and AGENT_ORDER not in indexes:
                await table.index_create(
                    AGENT_ORDER, lambda row: [row["run"], row["agent"], row["started_ms"], row["id"]]
                ).run(conn)
            if table_name == "posts" and "card_order" not in indexes:
                await table.index_create("card_order", lambda doc: [doc["card"], doc["ts"], doc["id"]]).run(
                    conn
                )
            if table_name == "posts" and "channel_order" not in indexes:
                await table.index_create("channel_order", lambda doc: [doc["run"], doc["ts"], doc["id"]]).run(
                    conn
                )
            if table_name == "executions" and "timeline" not in indexes:
                await table.index_create("timeline", lambda doc: [doc["started_ms"], doc["id"]]).run(conn)
            await table.index_wait().run(conn)

        await self.log.prepare(conn)
        await self.trace_log.prepare(conn)

        # Heal the gap if the service stopped after a status commit but before the task write.
        behind = (
            self.table.filter(lambda card: card["tracked_task"].default(None).ne(None))
            .without("history")
            .filter(
                lambda card: db.table("tasks").get(card["tracked_task"]["id"])["ts"].default(-1).lt(card["ts"])
            )
        )
        async for card in await behind.run(conn):
            await sync_agent_task(conn, card)

    def notify(self):
        # Waiters capture the current event BEFORE reading. A concurrent write cannot get lost.
        pending, self.changed = self.changed, asyncio.Event()
        pending.set()

    async def _consume(self, cursor, name):
        async for change in cursor:
            if "error" in change:
                raise ConnectionError("Changefeed overflow")
            if name == RUNS:
                # The catalog polls summaries. Don't rebuild every SSE board for a token sample.
                self.log.view.apply(change)
                continue
            if name == "executions":
                self.execution_version = uuid4().hex
            if name in INDEXES and (row := change.get("new_val")):
                self.inbox.notify(name, row)
            self.notify()
        raise ConnectionError("Changefeed closed")

    async def _watch_tables(self, conn):
        cursors = []
        async with asyncio.timeout(30):
            await self.prepare(conn)
            for name in TABLES:
                feed = await r.table(name).changes(
                    include_states=True, include_initial=name == RUNS, squash=False
                ).run(conn)
                async for item in feed:
                    if "error" in item:
                        raise ConnectionError("Feed unavailable")
                    if item.get("state") == "ready":
                        break
                    if name == RUNS and "new_val" in item:
                        self.log.view.apply(item)
                else:
                    raise ConnectionError("Feed closed before ready")
                cursors.append(feed)
        # One failed feed invalidates readiness. Resubscribe to all before the next snapshot.
        readers = [
            asyncio.create_task(self._consume(cursor, name))
            for name, cursor in zip(TABLES, cursors, strict=True)
        ]
        self.execution_version = uuid4().hex
        self.ready = True
        self.notify()
        try:
            await asyncio.gather(*readers)
        finally:
            self.ready = False
            self.inbox.disconnect()
            self.notify()
            for reader in readers:
                reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)

    async def watch(self):
        while True:
            try:
                async with await self.connect() as conn:
                    await self._watch_tables(conn)
            except (*DB_ERRORS, ProviderError) as exc:
                logger.warning("Changefeed disconnected (%s), reconnecting", type(exc).__name__)
            await asyncio.sleep(1)

    async def write(self, status: Status) -> bool:
        key = agent_key(status.run, status.agent)
        event_id = status.delivery_id or uuid4().hex
        manual, detached = False, set()

        def apply(old):
            # Keep both the status and the previous event in the same single-row transaction.
            prior = old.pluck("title", "state", "note", "ts").merge({"id": old["event_id"]})
            now = r.now().to_epoch_time().mul(1000).floor()
            timestamp = r.branch(old["ts"].default(0) >= now, old["ts"] + 1, now)
            # The first named milestone reserves a single ID in the atomic card update.
            # Concurrent milestones inherit it, even before the queue has received the first one.
            link = r.branch(old["state"].default("").eq("done"), None, old["tracked_task"].default(None))
            if manual or status.scheduled:
                # A claim is managed explicitly. Never retitle an unrelated blocked assignment.
                link = None
            elif status.track_task:
                new_task = {"id": event_id, "created_ts": timestamp}
                link = r.branch(
                    link.eq(None) | r.expr(list(detached)).contains(link["id"].default("")), new_task, link
                )
            # Keep the start event ID across progress reports, independent of task tracking.
            invocation = r.branch(old["state"].default("").eq("working"), old["invocation"].default(None), None)
            if status.start_hook:
                invocation = {"execution_id": event_id, "started_ms": timestamp, "mode": status.start_hook}
            elif status.scheduled:
                invocation = None
            doc = {
                "invocation": invocation,
                "id": key,
                "tracked_task": link,
                "run": status.run,
                "agent": status.agent,
                "title": status.title or old["title"].default(status.agent),
                "state": status.state,
                "note": status.note,
                "scheduled": status.scheduled,
                "next_steps": [step.model_dump(by_alias=True) for step in status.next_steps],
                "ts": timestamp,
                "joined_ts": old["joined_ts"].default(old["history"][-1]["ts"].default(old["ts"].default(now))),
                "event_id": event_id,
                "history": r.branch(old.eq(None), [], old["history"].prepend(prior).limit(LIMIT - 1)),
            }
            if status.delivery_id:
                # The hook may have lost its response after the database committed.
                ids = old["delivery_ids"].default([])
                doc["delivery_ids"] = ids.prepend(event_id).limit(LIMIT)
                doc = r.branch(ids.contains(event_id), old, doc)
            else:
                doc["delivery_ids"] = old["delivery_ids"].default([])
            if status.if_invocation:
                # An offline retry must never finish a newer run of the same worker.
                active = old["invocation"]["execution_id"].default("").eq(status.if_invocation)
                return r.branch(active & old["state"].default("").eq("working"), doc, old)
            if status.if_active:
                return r.branch(r.expr(["working", "queued"]).contains(old["state"].default("")), doc, old)
            return doc

        async with asyncio.timeout(6), await self.connect() as conn:
            if status.track_task:
                manual, detached = await active_assignments(conn, status.run, status.agent)
            # Keep the potentially long event journal on the database server.
            result = (
                await self.table.get(key)
                .replace(apply, return_changes="always" if status.delivery_id else True)
                .do(
                    lambda write: write.without("changes").merge(
                        {"current": write["changes"][0]["new_val"].without("history").default(None)}
                    )
                )
                .run(conn)
            )
            if result["errors"]:
                logger.error("Status write failed: %s", result["first_error"])
                raise ConnectionError("RethinkDB write failed")
            card = result["current"]
            if not card or card.get("event_id") != event_id:
                return False
            # A crash after updating the card can leave its execution missing.
            # Replay only the current event. The execution upsert is idempotent.
            if card.get("invocation") and card["state"] != "queued":
                await save_execution(
                    conn,
                    dict(
                        card["invocation"],
                        run=card["run"],
                        agent=card["agent"],
                        state=card["state"],
                        updated_ms=card["ts"],
                    ),
                )
            if card.get("tracked_task"):
                await sync_agent_task(conn, card)
            return bool(result["inserted"] or result["replaced"])

    async def read(self, run: str | None = None) -> dict:
        async with asyncio.timeout(6), await self.connect() as conn:
            # Keep charts and long reports off the SSE wire. A changed count wakes the open thread.
            activity = r.union(*(r.table(name).pluck("run", "ts") for name in ("agents", "tasks", "posts")))
            latest = activity.group("run").max("ts")["ts"].ungroup().order_by(r.desc("reduction"))
            runs = await latest["group"].coerce_to("array").run(conn)
            chosen = run or (runs[0] if runs else "default")
            docs = await self.table.get_all(chosen, index="run").coerce_to("array").run(conn)
            view = snapshot(chosen, runs, docs)
            view["execution_version"] = self.execution_version
            counts = (
                await r.table("posts")
                .get_all(chosen, index="run")
                .group("agent", "kind")
                .count()
                .ungroup()
                .coerce_to("array")
                .run(conn)
            )
            by_key = {tuple(row["group"]): row["reduction"] for row in counts}
            view["threads"] = {
                c["agent"]: {
                    "comments": by_key.get((c["agent"], "comment"), 0),
                    "reports": by_key.get((c["agent"], "report"), 0),
                }
                for c in view["cards"]
            }
            view["tasks"] = await list_tasks(conn, chosen)
            return view
