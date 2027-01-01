"""Execution snapshots and an immutable log of public agent messages.

A RethinkDB write is atomic within one document. Reserve an event on its
execution, archive it under a deterministic key, then publish the new head.
Any writer or a reconnect can finish an interrupted reservation safely.
"""
import asyncio
import time
from collections import deque
from hashlib import sha256
from itertools import product

from .errors import Conflict, ProviderError
from .live_activity import Durations, markers
from .workspace import ActivityEvent, TokenUsage

RUNS = "agent_runs"
EVENTS = "activity_events"
_ORDER = "activity_order"
_STEPS = "visible_steps"
_PAGE = 50
_IDENTITY = ("run", "execution", "agent", "parent", "title")
_SUBSETS = {"cached_input_tokens": "input_tokens", "reasoning_output_tokens": "output_tokens"}


def _key(run, execution):
    return sha256(f"{run}\0{execution}".encode()).hexdigest()


def _event_key(key, seq):
    return f"{key}:{seq:016}"


def _order(row):
    # '-' cannot be a Key. One multi-index covers every filter combination.
    return [[run, agent, parent, row["ts"], row["id"]]
            for run, agent, parent in product(("-", row["run"]), ("-", row["agent"]), ("-", row["parent"]))]


def _summary(old, event):
    head = {**old, **{k: v for k, v in event.items() if k not in ("id", "text", "usage", "ts")}}
    head["started_ms"] = old.get("started_ms", event["ts"])
    head["ts"] = max(old.get("ts", 0), event["ts"])
    head.setdefault("parent", None)
    if "text" in event or event["seq"] == 0 or event["kind"] == "final":
        head["step_seq"] = event["seq"]
    if event["kind"] == "status" and event.get("text"):
        head["preview"] = " ".join(event["text"].split())[:180]
        # A newer plain status supersedes the last description, not its measured percentage.
        if "progress" in head:
            head["progress"] = {**head["progress"], "doing": ""}
    if event.get("text"):
        head.update(markers(event))
    if "usage" in event:
        head["usage"] = event["usage"]
    return head


def _check(old, event):
    if old["kind"] == "final":
        raise Conflict("Запуск уже завершён. Используйте новый идентификатор запуска.")
    if any(old.get(k) != event.get(k) for k in _IDENTITY):
        raise Conflict("Этот запуск уже зарегистрирован с другими параметрами.")
    if any(value < old.get("usage", {}).get(k, 0) for k, value in event.get("usage", {}).items()):
        raise Conflict("Накопительный счётчик токенов уменьшился.")


def _rank(row):
    return row["ts"], row["id"]


def _missing(usage, subset):
    # A missing split is known to be zero if its total is zero.
    return int(usage.get(_SUBSETS[subset], 0) > 0 and subset not in usage)


class ActivityIndex:
    """Fold changefeed deltas once, retaining current agents, active runs and a short completion buffer."""

    def __init__(self):
        self.latest = {}
        self.active = {}
        self.live_recent = deque(maxlen=12)
        self.totals = {}
        self.missing = {}
        self.waiters = {}
        self.durations = Durations()
        self.tools = {}

    def observe_tools(self, batch):
        # Piggyback on the next activity update. Tool arrivals never wake the
        # workspace or read the trace journal, and a late span cannot reopen a run.
        key = _key(batch.run, batch.execution)
        if key not in self.active:
            return
        for event in batch.events:
            if event.kind == "tool.start" and event.ts >= self.tools.get(key, {}).get("ts", 0):
                self.tools[key] = {"ts": event.ts, "name": event.tool}

    def apply(self, change):
        row, old = change.get("new_val"), change.get("old_val") or {}
        if row is None:
            # Executions are append-only. A manual deletion requires a rebuild.
            raise ConnectionError("Execution removed")
        if ("pending" in row and old) or "ts" not in row:
            return False
        key = row["run"], row["agent"]
        if "pending" in row:
            row = {k: v for k, v in row.items() if k != "pending"}
        self.durations.observe(row)
        if key not in self.latest or _rank(row) >= _rank(self.latest[key]):
            self.latest[key] = row
        if row["state"] in ("queued", "working", "blocked") and row["kind"] != "final":
            self.active[row["id"]] = row
        else:
            # Keep explicit transitions only. Initial feed rows must not replay old finals.
            active = self.active.pop(row["id"], None)
            if active is not None and row["kind"] == "final":
                self.live_recent.appendleft(row)
            self.tools.pop(row["id"], None)
        totals = self.totals.setdefault(key, {"run": row["run"], "agent": row["agent"], "executions": 0, "measured": 0})
        totals["executions"] += int("ts" not in old)
        totals["measured"] += int("usage" in row) - int("usage" in old)
        current, previous = row.get("usage", {}), old.get("usage", {})
        for k in TokenUsage.model_fields:
            delta = current.get(k, 0) - previous.get(k, 0)
            totals[k] = totals.get(k, 0) + delta
            if k in _SUBSETS:
                count = _missing(current, k) - _missing(previous, k)
                self.missing[key, k] = self.missing.get((key, k), 0) + count
        for waiter in self.waiters.get((row["id"], row["seq"]), ()):
            waiter.set()
        return True

    def snapshot(self):
        rows = {row["id"]: row for row in self.latest.values()}
        rows.update(self.active)
        # A partial cache subtotal would look like an exact measurement.
        usage = []
        for key, totals in self.totals.items():
            row = totals.copy()
            for name, total in _SUBSETS.items():
                if not row[total] or self.missing[key, name]:
                    row.pop(name)
            usage.append(row)
        activity = []
        for row in sorted(rows.values(), key=_rank, reverse=True):
            item = self.durations.estimate(row)
            if tool := self.tools.get(row["id"]):
                item = {**item, "last_tool": tool}
            activity.append(item)
        # A newer execution by the same agent can displace a final between two polls.
        recent = [item for item in self.live_recent if item["id"] not in rows]
        return {"activity": activity, "usage": usage, "live_recent": recent}


class ActivityLog:
    def __init__(self, driver):
        self.r = driver
        self.runs = driver.table(RUNS)
        self.events = driver.table(EVENTS)
        self.view = ActivityIndex()

    async def prepare(self, conn):
        self.view = ActivityIndex()
        if _ORDER not in await self.runs.index_list().run(conn):
            await self.runs.index_create(_ORDER, _order, multi=True).run(conn)
        if _STEPS not in await self.events.index_list().run(conn):
            # Omit counter-only samples from the interactive timeline, even on very long runs.
            def step(row):
                visible = row.has_fields("text") | row["seq"].eq(0) | row["kind"].eq("final")
                return self.r.branch(visible, row["id"], None)

            await self.events.index_create(_STEPS, step).run(conn)
        await self.runs.index_wait(_ORDER).run(conn)
        await self.events.index_wait(_STEPS).run(conn)
        async for row in await self.runs.filter(lambda row: row.has_fields("pending")).run(conn):
            await self._publish(conn, row, restoring=True)

    async def _publish(self, conn, reserved, *, restoring=False):
        r = self.r
        old = reserved.copy()
        event = old.pop("pending")
        result = await self.events.insert(event, conflict=lambda _, prev, new:
                                          r.branch(prev.eq(new), prev, r.error("Event collision"))).run(conn)
        if result["errors"]:
            raise ProviderError("Не удалось записать событие запуска.")
        head = _summary(old, event)
        key = head["id"], head["seq"]
        # The same changefeed drives HTTP reads and long polls. A successful
        # POST must be reflected even in an immediate GET on this console.
        ack = asyncio.Event()
        waiters = self.view.waiters
        waiting = waiters.setdefault(key, set())
        waiting.add(ack)
        try:
            result = await self.runs.get(head["id"]).replace(
                lambda row: r.branch(row["pending"]["seq"].default(-1).eq(head["seq"]), head, row)
            ).run(conn)
            if result["errors"]:
                raise ProviderError("Не удалось обновить состояние запуска.")
            if result["replaced"] and not restoring:
                await ack.wait()
        finally:
            waiting.remove(ack)
            if not waiting:
                waiters.pop(key, None)
        return head

    async def _reserve(self, conn, target, reserved, expected):
        def reserve(current):
            matches = current["seq"].default(-1).eq(expected) & ~current.has_fields("pending").default(False)
            return self.r.branch(matches, reserved, current)

        result = await target.replace(reserve).run(conn)
        if result["errors"]:
            raise ProviderError("Не удалось сохранить событие запуска.")
        return result["inserted"] or result["replaced"]

    async def channel_exists(self, conn, run: str) -> bool:
        projects = self.r.table("projects")
        return await projects.contains(lambda p: p["chats"]["run"].contains(run)).run(conn)

    async def append(self, conn, data: ActivityEvent):
        key = _key(data.run, data.execution)
        event = data.model_dump(exclude_none=True)
        event.update(id=_event_key(key, data.seq), ts=data.ts if data.ts is not None else time.time_ns() // 1_000_000)
        target = self.runs.get(key)
        while True:
            old = await target.run(conn)
            if old and "pending" in old:
                await self._publish(conn, old)
                continue
            if old and old["seq"] >= data.seq:
                stored = await self.events.get(event["id"]).run(conn)
                if data.ts is None and stored:
                    event["ts"] = stored["ts"]
                if stored != event:
                    raise Conflict("Номер события устарел или уже занят.")
                return old
            if old:
                _check(old, event)
            elif data.parent:
                parent = self.runs.get(_key(data.run, data.parent))
                if not await parent.has_fields("ts").default(False).run(conn):
                    raise Conflict("Родительский запуск не найден в этом канале.")
            else:
                if not await self.channel_exists(conn, data.run):
                    raise Conflict("Канал не найден. Обновите доску.")
                if data.task_id:
                    task = self.r.table("tasks").get(data.task_id)
                    if await task["run"].default(None).run(conn) != data.run:
                        raise Conflict("Задача не найдена в этом канале.")
            expected = old["seq"] if old else -1
            reserved = {**(old or {"id": key}), "pending": event}

            if await self._reserve(conn, target, reserved, expected):
                return await self._publish(conn, reserved)

    async def root(self, conn, run, execution):
        # Parent links are immutable and may refer only to an existing execution.
        while True:
            row = await self.runs.get(_key(run, execution)).without("pending").default(None).run(conn)
            if not row or "ts" not in row:
                raise Conflict("Запуск не найден в этом канале.")
            if not row["parent"]:
                return row
            execution = row["parent"]

    async def tree(self, conn, root):
        """One indexed lookup per level, including older, completed siblings."""
        r = self.r

        def children(parent):
            scope = [root["run"], "-", parent]
            return self.runs.between(scope + [r.minval, r.minval], scope + [r.maxval, r.maxval], index=_ORDER)

        rows = [root]
        level = [root["execution"]]
        while level:
            batch = await r.expr(level).concat_map(children).without("pending").coerce_to("array").run(conn)
            rows.extend(sorted(batch, key=lambda row: (row["started_ms"], row["id"])))
            level = [row["execution"] for row in batch]
        return rows

    async def history(self, conn, run, agent, parent, before, execution):
        r = self.r
        scope = [run or "-", agent or "-", parent or "-"]
        end = [r.maxval, r.maxval]
        if before:
            stamp, key = before.split(":")
            end = [int(stamp), key]
        if execution:
            row = await self.runs.get(_key(run, execution)).run(conn)
            items = []
            if (row and "ts" in row and (not agent or row["agent"] == agent)
                    and (not parent or row["parent"] == parent) and (not before or _rank(row) < tuple(end))):
                row.pop("pending", None)
                items.append(row)
            return {"items": items, "next": None}
        rows = await (self.runs.between(scope + [r.minval, r.minval], scope + end, index=_ORDER)
                      .order_by(index=r.desc(_ORDER)).limit(_PAGE + 1).without("pending").coerce_to("array").run(conn))
        items = rows[:_PAGE]
        cursor = f"{items[-1]['ts']}:{items[-1]['id']}" if len(rows) > _PAGE else None
        return {"items": items, "next": cursor}

    async def messages(self, conn, run, execution, before, *, steps=False):
        key = _key(run, execution)
        end = _event_key(key, int(before) if before else 2**53)
        index = _STEPS if steps else "id"
        rows = await (self.events.between(key + ":", end, index=index).order_by(index=self.r.desc(index))
                      .limit(_PAGE + 1).coerce_to("array").run(conn))
        items = rows[:_PAGE]
        return {"items": items, "next": str(items[-1]["seq"]) if len(rows) > _PAGE else None}
