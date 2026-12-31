"""A run on the board is a mission. Each invocation has its own identity inside it."""

from hashlib import sha256

from rethinkdb import RethinkDB

r = RethinkDB()
r.set_loop_type("asyncio")
ORDER = "run_started"
AGENT_ORDER = "agent_started"


def execution_key(run: str, agent: str, execution_id: str) -> str:
    return sha256(f"{run}:{agent}:{execution_id}".encode()).hexdigest()


async def save_execution(conn, item: dict) -> bool:
    """Accept out-of-order delivery, including a terminal record with no start."""
    key = execution_key(item["run"], item["agent"], item["execution_id"])

    def advance(_key, old, new):
        same = old["mode"].eq(new["mode"]) & old["started_ms"].eq(new["started_ms"])
        final = new["state"].ne("working")
        progress = old["state"].eq("working") & (final | new["updated_ms"].gt(old["updated_ms"]))
        verified = (
            old["state"].eq("blocked")
            & new["verified"].default(False)
            & old["verified"].default(False).eq(False)
            & final
        )
        # A later verification adds facts, but must not inflate runtime or replace CLI usage.
        verified_row = old.merge(
            new.without(
                "id", "started_ms", "updated_ms", "input_tokens", "output_tokens", "tool_calls", "state"
            ),
            {
                "verified": True,
                "verified_ms": new["updated_ms"],
                "outcomes": new["outcomes"].default({}),
                "next_steps": new["next_steps"].default([]),
                "reasons": old["reasons"].default([]).set_union(new["reasons"].default([])),
            },
        )
        # A replay may annotate a legacy result only when every original field
        # (including timestamps, reasons and counts) is identical.
        annotate = (
            final
            & old.has_fields("next_steps").not_()
            & new["next_steps"].default([]).count().gt(0)
            & old.eq(new.without("next_steps"))
        )
        return r.branch(same & verified, verified_row, (same & progress) | annotate, new, old)

    result = await r.table("executions").insert(dict(item, id=key), conflict=advance).run(conn)
    if result["errors"]:
        raise ConnectionError("Execution write failed")
    return bool(result["inserted"] or result["replaced"])


async def list_executions(conn, run: str, limit: int, before: tuple[int, str] | None = None,
                          *, agent: str | None = None) -> list[dict]:
    scope = [run, agent] if agent else [run]
    index = AGENT_ORDER if agent else ORDER
    upper = [*scope, *before] if before else [*scope, r.maxval, r.maxval]
    return await (
        r.table("executions")
        .between([*scope, r.minval, r.minval], upper, index=index)
        .order_by(index=r.desc(index))
        .limit(limit)
        .coerce_to("array")
        .run(conn)
    )
