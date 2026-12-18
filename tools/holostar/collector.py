"""Read only the Codex metadata needed by HoloStar."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import os
import sqlite3
import time
import tomllib

HERE = Path(__file__).resolve().parent
PROJECT = Path(os.environ.get("HOLOSTARK_HOME") or HERE.parents[1])
HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser().resolve()
LIVE = {"running", "starting"}
TERMINAL = {"completed", "failed", "interrupted"}
QUIET_MS = 5 * 60_000
ACTIONS = {"commandExecution": "Команда", "fileChange": "Изменение файлов",
           "webSearch": "Поиск", "imageView": "Просмотр изображения",
           "agentMessage": "Ответ", "collabAgentToolCall": "Делегирование",
           "subAgentActivity": "Событие сабагента", "mcpToolCall": "Инструмент",
           "sleep": "Ожидание", "contextCompaction": "Сжатие контекста",
           "imageGeneration": "Генерация изображения"}


def project_key(path):
    return sha256(path.encode()).hexdigest()[:16]


def roles_in(folder):
    return {f.stem for f in (folder / "agents").glob("*.toml") if f.is_file()}


def identify(agent_role, path, roles):
    task = (path or "").rsplit("/", 1)[-1][:100]
    # Some clients record a task path and nickname but no agent_role.
    slug = task.lower().replace("-", "_")
    for role in sorted(roles, key=len, reverse=True):
        prefix = role.replace("-", "_")
        if slug == prefix or slug.startswith(prefix + "_"):
            if not agent_role or agent_role in (role, "default", "worker", "explorer"):
                return role, task[len(prefix):].lstrip("_-")
    return agent_role or "", task


def classify(status, age):
    if status in TERMINAL:
        return status
    if status == "inProgress":
        return "quiet" if age > QUIET_MS else "running"
    if not status and age < 30_000:
        return "starting"
    return "unknown"


def read_turns(db, thread, roles, now):
    child = thread["child"]
    role, task = identify(thread["agent_role"], thread["agent_path"], roles) if child else ("main", "")
    rows = db.execute("""
        SELECT turn_id, status, started_at, completed_at, duration_ms
        FROM history.thread_turns WHERE thread_id=?
        ORDER BY rollout_ordinal DESC LIMIT ?
    """, (thread["id"], -1 if child else 1)).fetchall()
    if not rows:
        rows = [dict(turn_id=None, status=None, started_at=None, completed_at=None, duration_ms=None)]
    for index, row in enumerate(rows):
        start = (row["started_at"] or thread["created_at"]) * 1000
        duration = row["duration_ms"]
        end = (row["completed_at"] or 0) * 1000
        if not end and duration is not None and row["status"] in TERMINAL:
            end = start + duration
        # The activity type suffices. Never read conversation text, commands or outputs.
        event = db.execute("""
            SELECT item_type, created_at_ms, completed_at_ms
            FROM history.thread_items WHERE thread_id=? AND turn_id=?
            ORDER BY rollout_ordinal DESC LIMIT 1
        """, (thread["id"], row["turn_id"])).fetchone()
        last = max(start, end, (event["created_at_ms"] or 0) if event else 0,
                   (event["completed_at_ms"] or 0) if event else 0)
        if index == 0 and row["status"] == "inProgress":
            last = max(last, thread["updated_at_ms"] or 0)
        state = classify(row["status"], now - last)
        if index and state in LIVE:
            state = "quiet"
        yield dict(id=thread["id"], turn=row["turn_id"] or "",
                   parent=thread["parent"] or "", role=role,
                   nickname=thread["agent_nickname"] or "", task=task,
                   model=thread["model"], effort=thread["reasoning_effort"],
                   project=project_key(thread["cwd"]), state=state,
                   action=ACTIONS.get(event["item_type"], "Обработка") if event else None,
                   start=start, end=end or None, last=last, duration=duration)


def snapshot(home, project, selected=None):
    now = int(time.time() * 1000)
    config_path = home / "config.toml"
    config = tomllib.loads(config_path.read_text(encoding="utf-8")) if config_path.is_file() else {}
    limit = config.get("agents", {}).get("max_concurrent_threads_per_session")
    if not all((home / name).is_file() for name in ("state_5.sqlite", "thread_history_1.sqlite")):
        # Voice telemetry also works before the first local CLI conversation.
        key = project_key(str(project))
        return dict(now=now, selected="all" if selected == "all" else key, projects={key: project.name},
                    roles=sorted(roles_in(home) | roles_in(project / ".codex")), limit=limit, main=[], runs=[])
    with closing(sqlite3.connect((home / "state_5.sqlite").as_uri() + "?mode=ro",
                                 uri=True, timeout=0.5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("ATTACH DATABASE ? AS history",
                   ((home / "thread_history_1.sqlite").as_uri() + "?mode=ro",))
        db.execute("BEGIN")
        threads = db.execute("""
            SELECT t.id, t.cwd, t.agent_nickname, t.agent_role, t.agent_path, t.model,
                   t.reasoning_effort, t.created_at, t.updated_at_ms, e.parent_thread_id AS parent,
                   (e.child_thread_id IS NOT NULL OR t.thread_source='subagent'
                     OR t.agent_path IS NOT NULL) AS child
            FROM threads AS t LEFT JOIN thread_spawn_edges AS e ON t.id=e.child_thread_id
            WHERE t.archived=0 AND t.cwd!='' ORDER BY t.updated_at_ms DESC
        """).fetchall()
        default = project_key(str(project))
        projects = {default: project.name}
        for thread in threads:
            cwd = thread["cwd"]
            projects[project_key(cwd)] = Path(cwd).name or "/"
        if selected not in projects and selected != "all":
            selected = default
        roles = roles_in(home)
        if selected in (default, "all"):
            roles.update(roles_in(project / ".codex"))
        main, runs = [], []
        for thread in threads:
            if selected != "all" and project_key(thread["cwd"]) != selected:
                continue
            target = runs if thread["child"] else main
            target.extend(read_turns(db, thread, roles, now))
    def ordering(r):
        return r["state"] in LIVE, r["last"]

    runs.sort(key=ordering, reverse=True)
    main.sort(key=ordering, reverse=True)
    return dict(now=now, selected=selected, projects=projects, roles=sorted(roles),
                limit=limit, main=main, runs=runs)
