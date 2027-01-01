"""Small, allowlisted view for local Codex clients. Keep dialogue and task text out."""

from time import time_ns

_LIMIT = 12


def _tokens(item):
    return item["input_tokens"] + item["output_tokens"]


def _age(now, stamp):
    return max(0, (now - stamp) // 1000)


def _current(row):
    return row["kind"] != "final" and row["state"] in {"working", "blocked", "queued"}


def _job(row, now, titles):
    active = _current(row)
    result = {
        "agent": row["agent"],
        "run": row["run"],
        "state": row["state"],
        "active": active,
        "updated_seconds_ago": _age(now, row["ts"]),
        "duration_seconds": _age(now if active else row["ts"], row["started_ms"]),
    }
    if titles:
        result["title"] = row["title"][:140]
    if active and row.get("progress"):
        result["percent"] = row["progress"]["percent"]
    if "usage" in row:
        result["tokens"] = _tokens(row["usage"])
    return result


def _question_groups(tasks, channels):
    """Keep distinct destinations even if the questions have identical text."""
    groups = {}
    for row in tasks:
        if not row.get("question_key"):
            continue
        if row["state"] == "blocked":
            counter = "waiting_for_user"
        elif row["state"] == "working" and row.get("answer"):
            counter = "waiting_for_agent"
        else:
            continue
        run, agent = row["run"], row["agent"]
        key = run, agent
        if key not in groups:
            groups[key] = {
                "run": run,
                "channel": channels[run]["channel"],
                "agent": agent,
                "waiting_for_user": 0,
                "waiting_for_agent": 0,
            }
        groups[key][counter] += 1
    # Keep actionable destinations first, preserving the board's newest-first order.
    return sorted(groups.values(), key=lambda group: not group["waiting_for_user"])


def summarize(page, limits, *, project=None, run=None, agent=None, titles=False):
    """Match exact names or IDs. Count all matching records before limiting the output."""
    now = time_ns() // 1_000_000
    projects = page["projects"]
    if project:
        projects = [item for item in projects if item["id"] == project] or [
            item for item in projects if item["title"].casefold() == project.casefold()
        ]
    if run:
        projects = [
            item
            for item in projects
            if any(chat["run"] == run for chat in item["chats"])
        ]
    if project and len(projects) > 1:
        return {"error": "ambiguous_project"}
    channels = {
        chat["run"]: {
            "project": item["title"],
            "channel": chat.get("title") or chat["run"],
        }
        for item in projects
        for chat in item["chats"]
        if not run or run == chat["run"]
    }
    if not channels and (project or run):
        return {
            "error": "No matching project or channel. Check the exact name or run ID."
        }

    def selected(row):
        return row["run"] in channels and (
            not agent or (row.get("agent") or "").casefold() == agent.casefold()
        )

    jobs = [row for row in page["activity"] if selected(row)]
    jobs.sort(key=lambda row: (not _current(row), -row["ts"]))
    tasks = [row for row in page["tasks"] if selected(row)]
    services = [row for row in page["cards"] if selected(row)]
    usage = [row for row in page["usage"] if selected(row)]
    if agent and not (jobs or services or tasks or usage):
        return {"error": "No matching agent in this scope. Check the exact agent name."}
    if agent:
        matched = {
            row["run"] for rows in (jobs, services, tasks, usage) for row in rows
        }
        channels = {key: info for key, info in channels.items() if key in matched}
    measured = sum(row["measured"] for row in usage)
    groups = _question_groups(tasks, channels)
    # Include the channel of every visible row, even on large multi-project boards.
    preferred = dict.fromkeys(
        row["run"] for rows in (groups, jobs, services) for row in rows[:_LIMIT]
    )
    if len(preferred) < _LIMIT:
        for key in channels:
            preferred[key] = None
            if len(preferred) == _LIMIT:
                break
    return {
        "channels": {key: channels[key]["project"] for key in preferred},
        "channel_count": len(channels),
        "working": sum(_current(row) and row["state"] == "working" for row in jobs),
        "blocked": sum(_current(row) and row["state"] == "blocked" for row in jobs),
        "queued": sum(_current(row) and row["state"] == "queued" for row in jobs),
        "questions_waiting_for_user": sum(g["waiting_for_user"] for g in groups),
        "answers_waiting_for_agent": sum(g["waiting_for_agent"] for g in groups),
        "question_groups": groups[:_LIMIT],
        "more_question_groups": max(0, len(groups) - _LIMIT),
        "open_tasks": sum(
            not row.get("question_key") and row["state"] not in {"done", "stopped"}
            for row in tasks
        ),
        "jobs": [_job(row, now, titles) for row in jobs[:_LIMIT]],
        "more_jobs": max(0, len(jobs) - _LIMIT),
        "services": [
            {"run": row["run"], "agent": row["agent"], "state": row["state"]}
            for row in services[:_LIMIT]
        ],
        "more_services": max(0, len(services) - _LIMIT),
        "all_time": {
            "executions": sum(row["executions"] for row in usage),
            "measured": measured,
            "tokens": sum(_tokens(row) for row in usage if row["measured"])
            if measured
            else None,
        },
        "account_limits": {
            "stale": limits["stale"],
            "observed_seconds_ago": _age(now, limits["observed_ms"])
            if limits["observed_ms"]
            else None,
            "windows": [
                {
                    "minutes": window["minutes"],
                    "used_percent": window["used_percent"],
                    "reset_in_seconds": _age(window["resets_ms"], now),
                }
                for window in limits["windows"]
                if not window["expired"]
            ],
        },
    }
