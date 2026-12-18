"""Read the current team and optionally publish a bounded agent milestone."""
import argparse
import json
import os
import time
import uuid

from . import store


def exchange(c, thread, stage=None):
    frame = store.r.table("boards").get("current").run(c)
    lookup = store.by_thread(frame)
    if thread not in lookup:
        raise RuntimeError("Session has not appeared in HoloStar yet")
    me = lookup[thread]
    root = me["parent"] or thread
    team = {key: row for key, row in lookup.items() if key == root or row["parent"] == root}
    if stage:
        if stage not in store.STAGES:
            raise ValueError("Unknown stage")
        store.save(c, "events", dict(id=uuid.uuid4().hex, at=time.time_ns()//1_000_000,
                   source="agent", event=stage, role=me["role"], thread=thread, turn=me["turn"],
                   project=me["project"]))
    events = store.recent(c, threads=team, limit=12)
    return dict(role=me["role"], team=[dict(role=row["role"], task=row["task"], state=row["state"])
                for row in team.values()], recent=[dict(role=e["role"], event=e["event"],
                at=e["at"], source=e["source"]) for e in events])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", nargs="?", choices=store.STAGES)
    args = parser.parse_args()
    try:
        with store.connect() as conn:
            print(json.dumps(exchange(conn, os.getenv("CODEX_THREAD_ID"), args.stage), ensure_ascii=False))
    except store.STORE_ERRORS:
        parser.exit(1, "HoloStar unavailable for this session.\n")
