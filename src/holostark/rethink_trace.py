"""Append-only public tool metadata, separate from the board's changefeeds."""
from hashlib import sha256

from .errors import Conflict, ProviderError
from .rethink_activity import ActivityLog
from .workspace import TraceBatch

TRACES = "trace_events"
_ORDER = "trace_order"
_PAGE = 500
_COLLISION = "Этот вызов уже записан с другими параметрами."


class TraceLog:
    def __init__(self, activity: ActivityLog):
        self.activity = activity
        self.r = activity.r
        self.events = self.r.table(TRACES)

    async def prepare(self, conn):
        if _ORDER not in await self.events.index_list().run(conn):
            await self.events.index_create(
                _ORDER, lambda row: [row["run"], row["trace_id"], row["ts"], row["id"]]
            ).run(conn)
        await self.events.index_wait(_ORDER).run(conn)

    async def append(self, conn, data: TraceBatch):
        r = self.r
        root = await self.activity.root(conn, data.run, data.execution)
        rows = {}
        for event in data.events:
            identity = (data.run, data.execution, event.kind, event.span_id)
            key = sha256("\0".join(identity).encode()).hexdigest()
            row = event.model_dump(exclude_none=True)
            row.update(id=key, run=data.run, execution=data.execution, trace_id=root["execution"])
            if rows.setdefault(key, row) != row:
                raise Conflict(_COLLISION)

        # Reject known collisions before writing. A concurrent writer may still
        # win a row, so compare inside the atomic insert as well.
        async for stored in await self.events.get_all(*rows).run(conn):
            if rows.pop(stored["id"]) != stored:
                raise Conflict(_COLLISION)
        receipt = {"run": data.run, "execution": data.execution, "accepted": len(data.events), "inserted": 0}
        if not rows:
            return receipt
        result = await self.events.insert(
            list(rows.values()), conflict=lambda _, old, new: r.branch(old.eq(new), old, r.error(_COLLISION))
        ).run(conn)
        if result["errors"]:
            if _COLLISION in result["first_error"]:
                raise Conflict(_COLLISION)
            raise ProviderError("Не удалось записать вызовы запуска.")
        return {**receipt, "inserted": result["inserted"]}

    async def history(self, conn, run, execution, before, known=None):
        r = self.r
        root = await self.activity.root(conn, run, execution)
        scope = [run, root["execution"]]
        end = [r.maxval, r.maxval]
        if before:
            stamp, key = before.split(":")
            end = [int(stamp), key]
        query = self.events.between(scope + [r.minval, r.minval], scope + end, index=_ORDER)
        response = {"trace_id": root["execution"], "task_id": root.get("task_id"), "items": [], "next": None}
        limit = _PAGE
        if known is not None and not before:
            # Always check the indexed range. A delayed result can have an
            # older timestamp than the browser's last event.
            total = response["total"] = await query.count().run(conn)
            if known <= total:
                limit = min(_PAGE, total - known)
        if limit:
            rows = await query.order_by(index=r.desc(_ORDER)).limit(limit + 1).coerce_to("array").run(conn)
            items = response["items"] = rows[:limit]
            if len(rows) > limit:
                response["next"] = f"{items[-1]['ts']}:{items[-1]['id']}"
        response["executions"] = await self.activity.tree(conn, root)
        return response
