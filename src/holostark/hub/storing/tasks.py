"""ReQL task queue shared by the FastAPI routes and direct database clients."""

import re
from typing import Literal
from uuid import uuid4

from rethinkdb import r

Action = Literal["claim", "done", "blocked", "release"]
_HOOK_SUFFIX = re.compile(r"-[a-fA-F0-9]{10}$")


class TaskNotFound(LookupError):
    """The specified task does not exist."""


class TaskConflict(ValueError):
    """The task is not available to the caller in its present state."""


def _assignments(agent: str) -> list[str | None]:
    """An agent can claim open tasks, exact assignments and tasks for its hook profile."""
    if not agent:
        raise ValueError("An agent ID is required")
    profile = _HOOK_SUFFIX.sub("", agent)
    # Never reinterpret a different full hook identity as a role.
    if profile == agent or _HOOK_SUFFIX.search(profile):
        return [None, agent]
    return [None, agent, profile]


def _available(row, agent: str):
    return (
        row["state"].eq("queued") & row["owner"].eq(None) & r.expr(_assignments(agent)).contains(row["agent"])
    )


async def count_available(conn, run: str, agent: str) -> int:
    """Hybrid hooks need only a number, even if a mission has many long tasks."""
    tasks = r.table("tasks").get_all(run, index="run")
    return await tasks.filter(lambda row: _available(row, agent)).count().run(conn)


async def queue_page(
    conn, run: str, agent: str, view: str, after: tuple[int, str] | None, limit: int
) -> list[dict]:
    """Read live assignments in creation order, excluding automatic status and completed work."""
    tasks = r.table("tasks").get_all(run, index="run").filter(lambda t: ~t["tracking"].default(False))
    if view == "pending":
        tasks = tasks.filter({"agent": agent, "state": "queued", "owner": None})
    elif view == "owned":
        tasks = tasks.filter(
            lambda t: t["owner"].eq(agent) & r.expr(["working", "blocked"]).contains(t["state"])
        )
    else:
        raise ValueError("Invalid task view")
    if after is not None:
        ts, key = after
        tasks = tasks.filter(lambda t: t["created_ts"].gt(ts) | (t["created_ts"].eq(ts) & t["id"].gt(key)))
    return await (
        tasks.order_by("created_ts", "id")
        .limit(limit)
        .pluck(
            "id", "run", "agent", "owner", "created_by", "state", "title", "body", "result", "ts", "created_ts"
        )
        .coerce_to("array")
        .run(conn)
    )


async def list_tasks(conn, run: str, agent: str | None = None) -> list[dict]:
    tasks = r.table("tasks").get_all(run, index="run")
    if agent is not None:
        tasks = tasks.filter(lambda row: _available(row, agent) | row["owner"].eq(agent))
    return await tasks.order_by("created_ts", "id").without("_claim_id").coerce_to("array").run(conn)


def _written(response: dict) -> dict:
    if response["errors"]:
        raise ConnectionError("RethinkDB task write failed")
    if response["skipped"]:
        raise TaskNotFound("Task not found")
    if response["unchanged"] or not response.get("changes"):
        raise TaskConflict("Task state, assignment or mission does not allow this action")
    return response["changes"][0]["new_val"]


async def create_task(
    conn, run: str, title: str, body: str = "", agent: str | None = None, created_by: str | None = None
) -> dict:
    now = r.now().to_epoch_time().mul(1000).floor()
    doc = {
        "id": uuid4().hex,
        "run": run,
        "title": title,
        "body": body,
        "agent": agent,
        "owner": None,
        "created_by": created_by,
        "state": "queued",
        "result": "",
        "created_ts": now,
        "ts": now,
    }
    return _written(await r.table("tasks").insert(doc, return_changes=True).run(conn))


async def transition(
    conn, task_id: str, action: Action, agent: str, result: str = "", *, run: str | None = None,
    expected_ts: int | None = None, claim_id: str | None = None,
) -> dict:
    """Check assignment, current state and ownership inside the same atomic document update."""
    if not agent:
        raise ValueError("An agent ID is required")
    target = {"claim": "working", "release": "queued", "done": "done", "blocked": "blocked"}.get(action)
    if target is None:
        raise ValueError("Unknown task action")

    def apply(row):
        owned = row["owner"].eq(agent)
        working = row["state"].eq("working")
        blocked = row["state"].eq("blocked")
        if action == "claim":
            allowed = _available(row, agent) | (owned & blocked)
            if expected_ts is not None:
                # Automatic delivery must never undo a manual claim, block or release.
                allowed = _available(row, agent) & row["agent"].eq(agent) & row["ts"].eq(expected_ts)
        elif action == "release":
            allowed = owned & (working | blocked)
        else:
            allowed = owned & working
        if run is not None:
            allowed = allowed & row["run"].eq(run)
        now = r.now().to_epoch_time().mul(1000).floor()
        update = {
            "state": target,
            "owner": None if action == "release" else agent,
            "result": result,
            "ts": r.branch(now > row["ts"], now, row["ts"] + 1),
        }
        # An explicit task command takes control away from automatic status updates.
        update["tracking"] = False
        # A manual transition invalidates an older delivery's retry token.
        update["_claim_id"] = claim_id
        # update() skips missing rows. An empty patch on an existing row reports unchanged.
        return r.branch(allowed, update, {})

    result = await r.table("tasks").get(task_id).update(apply, return_changes="always").run(conn)
    if claim_id and result["unchanged"]:
        # A previous response may have been lost. Only this live invocation can
        # recover its exact claim. A new process must inspect owned() instead.
        current = result["changes"][0]["new_val"]
        if (current.get("_claim_id"), current["run"], current["owner"], current["state"]) == (
            claim_id, run, agent, "working"
        ):
            current.pop("_claim_id")
            return current
    saved = _written(result)
    saved.pop("_claim_id", None)
    return saved


async def active_assignments(conn, run: str, agent: str) -> tuple[bool, set[str]]:
    """Check once per named milestone. An agent working on a claimed task needs no extra queue entry."""
    rows = await (
        r.table("tasks")
        .get_all(run, index="run")
        .filter(
            lambda t: (
                t["tracking"].default(False).eq(False)
                & (
                    (t["owner"].eq(agent) & t["state"].eq("working"))
                    | (t["created_by"].default(None).eq(agent) & t["from_status"].default(False))
                )
            )
        )
        .pluck("id", "owner", "state", "from_status")
        .coerce_to("array")
        .run(conn)
    )
    detached = {t["id"] for t in rows if t.get("from_status")}
    manual = any(t["owner"] == agent and t["state"] == "working" for t in rows)
    return manual, detached


async def sync_agent_task(conn, card: dict) -> None:
    """Publish a named assignment in the same queue read by the UI and direct ReQL clients."""
    link = card["tracked_task"]
    task = {
        "id": link["id"],
        "created_ts": link["created_ts"],
        "run": card["run"],
        "agent": card["agent"],
        "owner": card["agent"],
        "created_by": card["agent"],
        "title": card["title"],
        "body": "",
        "result": card["note"],
        "state": {"stopped": "blocked", "queued": "blocked"}.get(card["state"], card["state"]),
        "from_status": True,
        "tracking": True,
        "ts": card["ts"],
    }

    def newest(key, old, new):
        # A late write must never roll back progress or override an explicit claim, release or completion.
        allowed = old["tracking"].default(False) & old["ts"].lt(new["ts"]) & old["owner"].eq(new["owner"])
        return r.branch(allowed, new, old)

    result = await r.table("tasks").insert(task, conflict=newest).run(conn)
    if result["errors"]:
        raise ConnectionError("RethinkDB task synchronization failed")
