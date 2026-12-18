"""One collector for Codex metadata and the hook inbox, multiple local readers."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from rethinkdb import RethinkDB
from rethinkdb.errors import ReqlError

from . import collector, hook

r = RethinkDB()
DB = "holostar"
DB_CONFIG = Path.home() / ".config/holostar/db.conf"
INBOX = Path(os.environ.get("HOLOSTAR_INBOX", Path.home() / ".local/state/holostar/inbox"))
WINDOWS_INBOX = os.environ.get("HOLOSTAR_WINDOWS_INBOX")
STORE_ERRORS = (ReqlError, OSError, ValueError, RuntimeError)
STAGES = ("inspect", "design", "implement", "verify", "review", "evaluate", "done", "blocked")
last_sync = 0


def connect():
    secret = DB_CONFIG.read_text(encoding="utf-8").strip().removeprefix("initial-password=")
    return r.connect(host="127.0.0.1", port=28015, db=DB, password=secret, timeout=2)


def setup(c):
    if DB not in r.db_list().run(c):
        r.db_create(DB).run(c)
    for table in ("boards", "events"):
        if table not in r.table_list().run(c):
            r.table_create(table).run(c)
        r.table(table).wait().run(c)
    events = r.table("events")
    if "at" not in events.index_list().run(c):
        events.index_create("at").run(c)
    events.index_wait("at").run(c)


def save(c, table, docs):
    if not docs:
        return
    result = r.table(table).insert(docs, conflict="replace").run(c)
    if result["errors"]:
        raise RuntimeError("HoloStar write failed")


def by_thread(frame):
    # Collector sorts active and newest turns first.
    return {row["id"]: row for group in ("main", "runs") for row in reversed(frame[group])}


def transitions(previous, frame):
    """Emit real start and terminal times, including turns completed between polls."""
    old = {(row["id"], row["turn"]): row["state"]
           for group in ("main", "runs") for row in previous.get(group, [])}
    for group in ("main", "runs"):
        for row in frame[group]:
            thread, turn = row["id"], row["turn"]
            if not turn:
                continue
            before = old.get((thread, turn))
            steps = []
            if not before:
                steps.append(("started", row["start"]))
            if before != row["state"] and row["state"] in collector.TERMINAL:
                steps.append((row["state"], row["end"] or row["last"]))
            for event, at in steps:
                key = sha256(f"{thread}/{turn}/{event}".encode()).hexdigest()
                yield dict(id=key, source="history", thread=thread, turn=turn, at=at,
                           event=event, role=row["role"], project=row["project"])


def hook_event(record, lookup):
    if not isinstance(record, dict) or not re.fullmatch("[a-f0-9]{32}", str(record.get("id"))):
        raise ValueError("Invalid event ID")
    # Repeat the allowlist on ingestion. Files on disk are not trusted inputs.
    fields = hook.metadata(dict(hook_event_name=record.get("event"), session_id=record.get("thread"),
                                turn_id=record.get("turn"), agent_type=record.get("role"),
                                agent_id=record.get("agent"), tool_name=record.get("tool")))
    at = record.get("at")
    if not fields or type(at) is not int or not 0 < at < 10**14:
        raise ValueError("Invalid event")
    thread = fields["agent"] or fields["thread"]
    row = lookup.get(thread, {})
    return dict(id=record["id"], event=fields["event"], source="hook", at=at,
                thread=thread, turn=fields["turn"], parent=fields["thread"] if fields["agent"] else "",
                role=row.get("role") or fields["role"],
                project=row.get("project") or lookup.get(fields["thread"], {}).get("project"))


def drain(c, frame, inbox=INBOX, *, windows=False):
    lookup = by_thread(frame)
    for file in inbox.glob("*.json"):
        if not re.fullmatch("[0-9a-f]{32}", file.stem):
            continue
        try:
            if file.is_symlink() or file.stat().st_size > 4096:
                raise ValueError("Unexpected inbox entry")
            record = json.loads(file.read_bytes())
            if not windows and isinstance(record, dict) and record.get("source") == "voice":
                if (record.get("event") not in hook.VOICE_STAGES
                        or not isinstance(record.get("thread"), str)
                        or not re.fullmatch("[0-9a-f]{32}", record["thread"])
                        or type(record.get("at")) is not int or not 0 < record["at"] < 10**14):
                    raise ValueError("Invalid voice event")
                entry = dict(id=record.get("id"), thread=record["thread"], event=record["event"],
                             source="voice", at=record["at"], role="HoloStark", turn="",
                             project=frame["default"])
            else:
                entry = hook_event(record, lookup)
            if entry["id"] != file.stem:
                raise ValueError("Unexpected filename")
        except (ValueError, RecursionError):
            file.rename(file.with_suffix(".invalid"))
            continue
        # Native Windows threads belong to a different Codex profile. Their IDs
        # will never appear in the WSL SQLite snapshot.
        if windows:
            entry["project"] = "windows"
            if not entry["parent"] and not entry["role"]:
                entry["role"] = "main"
        # A WSL SessionStart hook may arrive before the first SQLite row.
        if not entry["project"] and time.time()*1000-entry["at"] < 10000:
            continue
        save(c, "events", entry)
        file.unlink(missing_ok=True)


def preserve_project_history(frame, project):
    """Keep the original event key while both paths name the same checkout."""
    alias = os.getenv("HOLOSTAR_PROJECT_ALIAS")
    if not alias:
        return
    legacy = Path(alias).expanduser().absolute()
    if not legacy.is_symlink() or legacy.resolve() != project:
        return
    current = frame["default"]
    original = collector.project_key(str(legacy))
    frame["default"] = original
    frame["projects"][original] = frame["projects"].pop(current)
    for group in ("main", "runs"):
        for row in frame[group]:
            if row["project"] == current:
                row["project"] = original


def sync(c, previous):
    global last_sync
    frame = collector.snapshot(collector.HOME, collector.PROJECT, "all")
    frame.pop("now")
    frame.update(id="current", default=collector.project_key(str(collector.PROJECT)),
                 global_roles=sorted(collector.roles_in(collector.HOME)))
    preserve_project_history(frame, collector.PROJECT)
    if WINDOWS_INBOX:
        frame["projects"]["windows"] = "Windows"
    if frame != previous:
        save(c, "events", list(transitions(previous, frame)))
        save(c, "boards", frame)
    drain(c, frame)
    if WINDOWS_INBOX:
        try:
            drain(c, frame, Path(WINDOWS_INBOX), windows=True)
        except OSError as exc:
            # A locked file on the Windows volume must not stall WSL updates.
            print("Windows inbox retry:", type(exc).__name__, flush=True)
    last_sync = time.monotonic()
    return frame


def collect():
    INBOX.mkdir(parents=True, mode=0o700, exist_ok=True)
    while True:
        try:
            with connect() as c:
                setup(c)
                previous = r.table("boards").get("current").run(c) or {}
                while True:
                    previous = sync(c, previous)
                    time.sleep(1.5)
        except STORE_ERRORS + (sqlite3.Error,) as exc:
            print("Collector retry:", type(exc).__name__, flush=True)
            time.sleep(3)


def recent(c, selected=None, threads=None, limit=40):
    query = r.table("events").order_by(index=r.desc("at"))
    if selected and selected != "all":
        query = query.filter({"project": selected})
    if threads is not None:
        query = query.filter(lambda doc: r.expr(list(threads)).contains(doc["thread"]))
    return list(query.limit(limit).run(c))


def short(row):
    return {key: value[-10:] if key in ("id", "turn", "parent") else value for key, value in row.items()}


def board(selected):
    with connect() as c:
        frame = r.table("boards").get("current").run(c)
        if not frame:
            raise RuntimeError("Collector starting")
        if selected != "all" and selected not in frame["projects"]:
            selected = frame["default"]
        events = recent(c, selected)
    lookup = by_thread(frame)
    feed = []
    for event in events:
        row = lookup.get(event["thread"], {})
        feed.append(dict(at=event["at"], event=event["event"], source=event["source"],
                         thread=event["thread"][-10:], role=event["role"] or row.get("role", ""),
                         nickname=row.get("nickname", ""), project=event["project"]))
    def visible(group):
        return [short(row) for row in frame[group] if selected in ("all", row["project"])]

    roles = frame["roles"] if selected in (frame["default"], "all") else frame["global_roles"]
    return dict(now=int(time.time()*1000), selected=selected, projects=frame["projects"],
                roles=roles, main=visible("main"), runs=visible("runs"), limit=frame["limit"],
                events=feed, store="RethinkDB", stale=not last_sync or time.monotonic()-last_sync > 10)
