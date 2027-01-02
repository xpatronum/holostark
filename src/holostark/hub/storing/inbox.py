"""Addressed work lives on the original documents. The changefeed only wakes readers."""

import asyncio
from collections import defaultdict
from contextlib import contextmanager

from rethinkdb import r

INDEX = "agent_inbox"
PENDING = "_pending_delivery"


def message_index(row):
    return r.branch(row[PENDING].default(False), [row["run"], row["agent"], row["ts"], row["id"]], None)


def assignment_index(row):
    # Releasing an assignment deliberately returns it to manual control. Never
    # immediately claim it again in a busy loop.
    fresh = (
        row["agent"].ne(None)
        & row["state"].eq("queued")
        & row["owner"].eq(None)
        & row["tracking"].default(False).not_()
        & row["created_ts"].eq(row["ts"])
    )
    return r.branch(fresh, [row["run"], row["agent"], row["ts"], row["id"]], None)


INDEXES = {"posts": message_index, "tasks": assignment_index}


async def insert_post(conn, post: dict) -> dict:
    if post["kind"] == "comment" and post["agent"] and post["author"] != post["agent"]:
        post = {**post, PENDING: True}
    result = await r.table("posts").insert(post, return_changes=True).run(conn)
    if result["errors"]:
        raise ConnectionError("Could not save the post")
    saved = result["changes"][0]["new_val"]
    saved.pop(PENDING, None)
    return saved


async def acknowledge(conn, run: str, agent: str, post_id: str) -> bool:
    # Validate the address and update the one delivery marker atomically.
    def update(row):
        matches = row["run"].eq(run) & row["agent"].eq(agent) & row.has_fields(PENDING)
        return r.branch(matches, {PENDING: False}, {})

    result = await r.table("posts").get(post_id).update(update, return_changes="always").run(conn)
    if result["errors"]:
        raise ConnectionError("Could not acknowledge the message")
    if result["skipped"]:
        return False
    saved = result["changes"][0]["new_val"]
    return saved["run"] == run and saved["agent"] == agent and saved.get(PENDING) is False


async def next_event(conn, run: str, agent: str, tables: tuple[str, ...]) -> dict | None:
    def oldest(table):
        return (
            r.table(table)
            .between([run, agent, r.minval, r.minval], [run, agent, r.maxval, r.maxval], index=INDEX)
            .order_by(index=INDEX)
            .limit(1)
            .without(PENDING)
        )

    rows = await r.union(*(oldest(name) for name in tables)).coerce_to("array").run(conn)
    if not rows:
        return None
    row = min(rows, key=lambda item: (item["ts"], item["id"]))
    return {"message" if row.get("kind") == "comment" else "task": row}


class Inbox:
    """Process-local wakeups, shared by all subscriptions on the Hub event loop."""

    def __init__(self):
        self._waiters = defaultdict(set)

    @contextmanager
    def subscribe(self, run: str, agent: str, tables: tuple[str, ...]):
        changed = asyncio.Event()
        keys = [(table, run, agent) for table in tables]
        for key in keys:
            self._waiters[key].add(changed)
        try:
            yield changed
        finally:
            for key in keys:
                listeners = self._waiters[key]
                listeners.remove(changed)
                if not listeners:
                    del self._waiters[key]

    def notify(self, table: str, row: dict):
        if table == "posts" and not row.get(PENDING):
            return
        if table == "tasks" and row.get("state") != "queued":
            return
        for waiter in self._waiters.get((table, row.get("run"), row.get("agent")), ()):
            waiter.set()

    def disconnect(self):
        for listeners in self._waiters.values():
            for waiter in listeners:
                waiter.set()
