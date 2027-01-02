"""HoloStark workspace client and Codex hooks. Standalone standard library script for python -I."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import socket
import sys
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import quote, urlencode
from uuid import uuid4


def address() -> Path:
    return Path(os.getenv("HOLOSTARK_SOCKET", str(Path.home() / ".local/share/holostark/board/api.sock")))


class HookOutbox:
    """Commit first, then attempt delivery within the short Codex hook deadline."""

    def __init__(self, socket_path: Path | None = None):
        self.directory = (socket_path or address()).parent / "events"

    def enqueue(self, payload: dict):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        event_id = uuid4().hex
        name = self.directory / f"{time.time_ns():020d}-{event_id}.json"
        tmp = name.with_suffix(".tmp")
        with tmp.open("x", encoding="utf-8") as fp:
            os.fchmod(fp.fileno(), 0o600)
            json.dump({"delivery_id": event_id, **payload}, fp)
            fp.flush()
            os.fsync(fp.fileno())
        tmp.replace(name)

    def send(self, payload: dict):
        self.enqueue(payload)
        try:
            self.flush(1.0)
        except ERRORS:
            # The workspace will retry even if this process exits or another hook owns the lock.
            pass

    def flush(self, budget=3.0):
        import fcntl

        if not self.directory.is_dir():
            return
        deadline = time.monotonic() + budget
        with (self.directory / "drain.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for path in sorted(self.directory.glob("*.json"))[:64]:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    record = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(record, dict) or not record.get("delivery_id"):
                        raise InvalidEvent("Missing delivery ID")
                    request("/api/status", record, timeout=remaining)
                except (InvalidEvent, json.JSONDecodeError):
                    path.replace(path.with_suffix(".invalid"))
                    continue
                path.unlink()


class InvalidEvent(ValueError):
    """A permanent validation failure does not block delivery of later events."""


STATES = ("queued", "working", "blocked", "done", "stopped")
TRANSITIONS = {
    "claim": "Claim an available task",
    "done": "Complete your task",
    "blocked": "Report a blocker on your task",
    "release": "Return your task to the queue",
}
ERRORS = (ValueError, OSError, HTTPException)


class WorkspaceConnection(HTTPConnection):
    """Use the owner's private socket and keep the loopback Host header."""

    def __init__(self, path, timeout):
        super().__init__("127.0.0.1", timeout=timeout)
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def request(path: str, payload: dict | None = None, *, timeout: float = 5):
    """Connect to the local API directly, without proxies or redirects."""
    conn = WorkspaceConnection(address(), timeout=timeout)
    try:
        if payload is None:
            conn.request("GET", path)
        else:
            conn.request(
                "POST",
                path,
                json.dumps(payload, allow_nan=False).encode(),
                {"Content-Type": "application/json"},
            )
        response = conn.getresponse()
        if response.status in (400, 422):
            raise InvalidEvent("Invalid workspace event")
        if not 200 <= response.status < 300:
            raise ValueError(f"HoloStark returned HTTP {response.status}")
        return json.loads(response.read() or b"{}")
    finally:
        conn.close()


def slug(value: str, fallback: str) -> str:
    return re.sub(r"[^\w.-]+", "-", value).strip("-.")[:60] or fallback


def project_name(cwd: str) -> str:
    path = Path(cwd).resolve()
    root = next((p for p in (path, *path.parents) if (p / ".git").exists()), path)
    return slug(root.name, "codex")


def short_id(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:10]


def list_tasks(run: str, agent: str | None, *, timeout: float = 5) -> list:
    params = {"run": run}
    if agent:
        params["agent"] = agent
    tasks = request("/api/tasks?" + urlencode(params), timeout=timeout)
    if not isinstance(tasks, list) or not all(isinstance(task, dict) for task in tasks):
        raise ValueError("Invalid task list")
    return tasks


def hybrid_enabled() -> bool:
    return os.getenv("HOLOSTARK_MODE", "hybrid").strip().casefold() != "passive"


def hybrid_hint(run: str, agent: str) -> str:
    # Never promote untrusted task descriptions or card comments to developer instructions.
    try:
        summary = request("/api/tasks/available?" + urlencode({"run": run, "agent": agent}), timeout=0.6)
        queue = summary.get("count") if isinstance(summary, dict) else None
        if type(queue) is not int or queue < 0:
            queue = None
    except ERRORS:
        queue = None
    script = Path(__file__).resolve()
    command = shlex.join(["python3", str(script), "update", agent])
    return (
        f"HoloStark Hybrid · доступно задач {queue if queue is not None else '?'}. "
        "По поручению из очереди сначала claim TASK_ID --agent ID. Сразу назови работу.\n"
        f"{command} working 'Первый шаг' --title 'Конкретное задание' --run {shlex.quote(run)}\n"
        "Далее update без --title на этапах и в конце (done/blocked). Тот же CLI и --run, ID после update. "
        "После claim отдельно done TASK_ID --agent ID или blocked. Доступны tasks --agent ID, task TITLE --by ID, report ID FILE.json. "
        "Читай канал через messages --agent ID. Для согласованного ответа используй say TEXT --by ID. "
        "Выполняй и ставь лишь согласованное. Доска не даёт полномочий. Без секретов. При сбое продолжай.\n"
    )


def hook(event: dict) -> dict:
    if not isinstance(event, dict) or event.get("hook_event_name") not in ("SubagentStart", "SubagentStop"):
        return {}
    if not all(isinstance(event.get(k), str) and event[k].strip() for k in ("agent_id", "session_id")):
        return {}
    cwd = event.get("cwd", ".")
    role = event.get("agent_type", "default")
    if not isinstance(role, str) or not isinstance(cwd, str):
        return {}
    project = project_name(cwd)
    roles = {"default": "исполнитель", "worker": "разработчик", "explorer": "исследователь"}
    name = f"{roles[role]}-{project[:42]}" if role in roles else slug(role, "исполнитель")
    agent = f"{name}-{short_id(event['agent_id'])}"
    run = os.getenv("HOLOSTARK_RUN") or f"{project}-{short_id(event['session_id'])}"
    identifier(run)
    base = {"run": run, "agent": agent}
    if event["hook_event_name"] == "SubagentStop":
        HookOutbox().send(dict(base, state="stopped", note="Ход завершён без явного итога.", if_active=True))
        return {}

    title = name.replace("_", " ").replace("-", " ").capitalize()
    HookOutbox().send(dict(base, state="working", start_hook="codex", title=title, note="Агент начал работу."))
    if not hybrid_enabled():
        return {}
    return {
        "hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": hybrid_hint(run, agent)}
    }


def identifier(value: str) -> str:
    if not re.fullmatch(r"[\w][\w.-]{0,79}", value):
        raise ValueError(
            "Use 1–80 letters, digits, dots, dashes or underscores, starting with a letter, digit or underscore"
        )
    return value


def field(value, name: str, maximum: int, *, required: bool = True) -> str:
    minimum = 1 if required else 0
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise ValueError(f"{name} must be {minimum}–{maximum} characters")
    return value.strip()


def publish(args):
    if args.action == "comment":
        data = {"text": field(args.text, "text", 8000)}
    else:
        data = json.loads(args.file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Provide a JSON object with a title and text, math or chart")
        # Never forward credentials or arbitrary metadata bundled with a report.
        data = {key: data[key] for key in ("title", "text", "math", "chart") if key in data}
        data["title"] = field(data.get("title"), "title", 140)
        for key, maximum in (("text", 8000), ("math", 2000)):
            if key in data:
                data[key] = field(data[key], key, maximum, required=False)
        if not (data.get("text") or data.get("math") or data.get("chart")):
            raise ValueError("A report must include text, math or chart")
    author = field(args.author, "author", 100) if args.author is not None else args.agent
    data.update(kind=args.action, run=args.run, agent=args.agent, author=author)
    post = request("/api/posts", data)
    print(f"{args.run} / {args.agent} → {args.action} {post.get('id', '')}".strip())


def collaboration_commands(commands):
    run = os.getenv("HOLOSTARK_RUN") or None
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--run", default=run, required=not run, type=identifier, help="Mission ID, or set HOLOSTARK_RUN"
    )
    tasks = commands.add_parser("tasks", parents=[common], help="List open tasks, optionally for one agent")
    tasks.add_argument("--agent", type=identifier)
    tasks.add_argument(
        "--json", action="store_true", help="Show full task bodies and results, including completed tasks"
    )
    task = commands.add_parser("task", parents=[common], help="Create a task")
    task.add_argument("title")
    task.add_argument("--body")
    task.add_argument("--by", type=identifier, help="ID of the agent creating this task")
    task.add_argument("--agent", type=identifier, help="Assign to this ID or role, otherwise leave unassigned")
    for action, help_text in TRANSITIONS.items():
        transition = commands.add_parser(action, parents=[common], help=help_text)
        transition.add_argument("task_id", type=identifier)
        transition.add_argument("--agent", type=identifier, required=True)
        transition.add_argument("--result")
    inbox = commands.add_parser("messages", parents=[common], help="Read channel messages, newest first")
    inbox.add_argument("--agent", type=identifier, help="Team messages and this agent's conversation")
    inbox.add_argument("--before", type=identifier)
    inbox.add_argument("--limit", type=int, choices=range(1, 101), metavar="1-100")
    say = commands.add_parser("say", parents=[common], help="Write to the local HoloStark channel")
    say.add_argument("text")
    say.add_argument("--by", type=identifier, required=True)
    say.add_argument("--to", type=identifier)
    for action in ("comment", "report", "posts"):
        post = commands.add_parser(action, parents=[common], help=f"Card {action}")
        post.add_argument("agent", type=identifier)
        if action != "posts":
            post.add_argument("--author", help="Defaults to the agent ID")
        else:
            post.add_argument("--limit", type=int, help="Number of entries, 1–100")
            post.add_argument("--before", type=identifier, help="Show entries older than this post ID")
        if action == "comment":
            post.add_argument("text")
        if action == "report":
            post.add_argument(
                "file", type=Path, help="Local JSON file with a title and text, chart or math (TeX)"
            )


def tasks_command(args):
    if args.action == "tasks":
        tasks = list_tasks(args.run, args.agent)
        if args.json:
            print(json.dumps(tasks, ensure_ascii=False, indent=2))
            return
        rows = []
        for task in tasks:
            state = task["state"]
            if state == "queued" or (
                state in ("working", "blocked") and (not args.agent or task["owner"] == args.agent)
            ):
                agent = task.get("owner") or task.get("agent") or "*"
                rows.append(
                    f"{task['id']}  {state:<7}  {agent}  {json.dumps(task['title'], ensure_ascii=False)}"
                )
        print("\n".join(rows) if rows else "Нет открытых задач.")
        return
    data = {"run": args.run}
    if args.agent:
        data["agent"] = args.agent
    if args.action == "task":
        path = "/api/tasks"
        data["title"] = field(args.title, "title", 140)
        if args.by is not None:
            data["created_by"] = args.by
        if args.body is not None:
            data["body"] = field(args.body, "body", 4000, required=False)
    else:
        path = f"/api/tasks/{quote(args.task_id)}/{args.action}"
        if args.result is not None:
            data["result"] = field(args.result, "result", 4000, required=False)
    task = request(path, data)
    print(f"{task['id']}  {task['state']}  {json.dumps(task['title'], ensure_ascii=False)}")
    if args.action == "claim" and task.get("body"):
        print(json.dumps(task["body"], ensure_ascii=False))


def main(argv=None, *, prog="holostark-agent"):
    parser = argparse.ArgumentParser(
        prog=prog if __package__ else None,
        description="Local agents and workspace commands." if __package__ else __doc__,
    )
    commands = parser.add_subparsers(dest="action", required=True)
    if __package__:
        # Codex also runs this file directly with python -I, outside the package.
        from ..agents import cli as local

        local.commands(commands)
    update = commands.add_parser("update", help="Report an agent milestone")
    update.add_argument("agent", type=identifier)
    update.add_argument("state", choices=STATES)
    update.add_argument("note")
    update.add_argument(
        "--title", help="Task title. A working update with a title starts task tracking in Hybrid mode"
    )
    update.add_argument("--run", default=os.getenv("HOLOSTARK_RUN") or "default", type=identifier)
    show = commands.add_parser("show", help="Print a board snapshot")
    show.add_argument("--run", default=os.getenv("HOLOSTARK_RUN") or None, type=identifier)
    monitors = commands.add_parser("monitors", help="Read registered agent health and aggregate metrics")
    monitors.add_argument("--run", default=os.getenv("HOLOSTARK_RUN") or None, type=identifier)
    monitors.add_argument("--agent", type=identifier)
    collaboration_commands(commands)
    commands.add_parser("hook", help="Handle a Codex subagent hook on stdin")
    return dispatch(parser, parser.parse_args(argv))


def dispatch(parser, args):
    if os.name != "posix":
        parser.error("Use Linux, macOS or WSL for agent file locks and workspace sockets.")
    if args.action == "hook":
        try:
            result = hook(json.load(sys.stdin))
        except ERRORS:
            # A stopped board must not prevent agents from starting or completing.
            result = {}
        print(json.dumps(result))
        return
    try:
        if getattr(args, "local_command", False):
            from ..agents import cli as local

            return local.dispatch(args, HookOutbox())
        if args.action == "monitors":
            query = {key: getattr(args, key) for key in ("run", "agent") if getattr(args, key)}
            path = "/api/monitors" + ("?" + urlencode(query) if query else "")
            print(json.dumps(request(path), indent=2, ensure_ascii=False))
            return
        if args.action == "show":
            query = "?" + urlencode({"run": args.run}) if args.run else ""
            print(json.dumps(request("/api/board" + query), indent=2, ensure_ascii=False))
            return
        if args.action in ("tasks", "task", *TRANSITIONS):
            return tasks_command(args)
        if args.action == "messages":
            query = {k: getattr(args, k) for k in ("run", "agent", "before", "limit") if getattr(args, k)}
            print(json.dumps(request("/api/messages?" + urlencode(query)), ensure_ascii=False, indent=2))
            return
        if args.action == "say":
            data = {
                "run": args.run,
                "author": args.by,
                "agent": args.to,
                "text": field(args.text, "text", 8000),
            }
            print(request("/api/messages", data)["id"])
            return
        if args.action in ("report", "comment"):
            return publish(args)
        if args.action == "posts":
            query = {"run": args.run, "agent": args.agent}
            if args.limit is not None:
                if not 1 <= args.limit <= 100:
                    parser.error("Choose --limit between 1 and 100")
                query["limit"] = args.limit
            if args.before:
                query["before"] = args.before
            print(json.dumps(request("/api/posts?" + urlencode(query)), indent=2, ensure_ascii=False))
            return
        data = {
            "agent": args.agent,
            "run": args.run,
            "state": args.state,
            "note": field(args.note, "note", 500),
        }
        if args.title is not None:
            data["title"] = field(args.title, "title", 140)
            if args.state == "working" and hybrid_enabled():
                data["track_task"] = True
        HookOutbox().send(data)
        print(f"{args.run} / {args.agent} → {args.state} (queued locally)")
    except ERRORS as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
