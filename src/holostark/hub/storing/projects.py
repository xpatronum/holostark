"""Project catalogue over existing runs. A run is the durable address of one conversation."""

import asyncio
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field

from src.holostark.hub.callsigns import roster
from src.holostark.hub.extension import plugin
from src.holostark.hub.storing.rethink import LIMIT, r, snapshot

HOOK = re.compile(r"-[a-f0-9]{10}$", re.IGNORECASE)
NAMES = {"holostark": "HoloStark", "hermes": "Hermes"}


def project_id(run: str) -> str:
    return HOOK.sub("", run)


@dataclass
class Project:
    id: str
    title: str
    chats: list[dict] = field(default_factory=list)

    def label_channels(self):
        self.chats.sort(key=lambda chat: (chat["run"] != self.id, chat["run"]))
        used = {chat["title"].casefold() for chat in self.chats if chat["title"]}
        number = 0
        for chat in self.chats:
            if chat["title"]:
                continue
            if chat["run"] == self.id and "общий" not in used:
                chat["title"] = "Общий"
                continue
            number += 1
            while f"сессия {number}" in used:
                number += 1
            chat["title"] = f"Сессия {number}"


class Catalogue:
    """Named chats override inferred labels. Never modify old status, task or hook keys."""

    def __init__(self, projects, chats, activity):
        self.projects = {p["id"]: Project(p["id"], p["title"]) for p in projects}
        self.sessions = {}
        for chat in chats:
            self.add(chat["id"], chat["project"], chat["title"], chat["ts"])
        for row in activity:
            self.add(row["group"], ts=row["reduction"])
        for project in projects:
            self.add(project["id"])
        for project in self.projects.values():
            project.label_channels()

    def add(self, run: str, project: str | None = None, title: str = "", ts: int = 0):
        if run in self.sessions:
            current = self.sessions[run]
            current["ts"] = max(current["ts"], ts)
            return
        key = project or project_id(run)
        group = self.projects.setdefault(
            key, Project(key, plugin().projects.get(key, NAMES.get(key, key.replace("-", " ").capitalize())))
        )
        chat = {"run": run, "project": key, "title": title, "ts": ts}
        group.chats.append(chat)
        self.sessions[run] = chat

    def channels(self, run: str | None, project: str | None) -> list[str]:
        if run:
            if run not in self.sessions:
                self.add(run)
                self.projects[project_id(run)].label_channels()
            return [run]
        if project:
            group = self.projects.get(project)
            return [chat["run"] for chat in group.chats] if group else []
        groups = sorted(self.projects.values(), key=lambda item: item.title.casefold())
        return [chat["run"] for group in groups for chat in group.chats]

    def entries(self):
        result = []
        for project in self.projects.values():
            entry = asdict(project)
            for chat in entry["chats"]:
                del chat["ts"]
            result.append(entry)
        return sorted(result, key=lambda p: p["title"].casefold())

    @classmethod
    async def read(cls, conn):
        activity = r.union(*(r.table(name).pluck("run", "ts") for name in ("agents", "tasks", "posts")))
        latest = activity.group("run").max("ts")["ts"].ungroup().coerce_to("array")
        projects = r.table("projects").coerce_to("array")
        chats = r.table("chats").coerce_to("array")
        return cls(*await r.expr([projects, chats, latest]).run(conn))


@dataclass(frozen=True)
class Selection:
    run: str | None = None
    project: str | None = None


class Workspace:
    def __init__(self, store):
        self.store = store

    async def people(self):
        # The command palette needs identity only. Keep messages, notes and task bodies off this endpoint.
        async with asyncio.timeout(6), await self.store.connect() as conn:
            entries = (
                await self.store.table.pluck("run", "agent", "joined_ts", "ts").coerce_to("array").run(conn)
            )
        by_run = defaultdict(dict)
        for entry in entries:
            by_run[entry["run"]][entry["agent"]] = entry.get("joined_ts", entry["ts"])
        return [
            {"run": run, "agent": key, **profile}
            for run, joined in by_run.items()
            for key, profile in roster(joined, joined=joined).items()
        ]

    async def read(self, selection: Selection):
        async with asyncio.timeout(8), await self.store.connect() as conn:
            catalogue = await Catalogue.read(conn)
            selected = catalogue.channels(selection.run, selection.project)

            def rows(table):
                if not selected:
                    return r.expr([])
                return r.table(table).get_all(r.args(selected), index="run")

            # Only the latest LIMIT events can be rendered. Keep older history in the database.
            documents = await rows("agents").without("history").coerce_to("array").run(conn)
            events = []
            if documents:
                events = await (
                    rows("agents")
                    .concat_map(
                        lambda item: item["history"].map(
                            lambda event: event.merge({"run": item["run"], "agent": item["agent"]})
                        )
                    )
                    .order_by(r.desc("ts"), r.desc("id"))
                    .limit(LIMIT)
                    .coerce_to("array")
                    .run(conn)
                )
            counts = (
                await rows("posts").group("run", "agent", "kind").count().ungroup().coerce_to("array").run(conn)
            )
            tasks = await rows("tasks").order_by("created_ts", "id").coerce_to("array").run(conn)
            return self.compose(catalogue, selection, selected, documents, events, counts, tasks)

    def compose(self, catalogue, selection, selected, documents, events, counts, tasks):
        histories = defaultdict(list)
        for item in events:
            histories[item["run"], item["agent"]].append(item)
        groups = defaultdict(list)
        for doc in documents:
            groups[doc["run"]].append(dict(doc, history=histories[doc["run"], doc["agent"]]))
        cards, timeline = [], []
        for run, docs in groups.items():
            view = snapshot(run, [], docs)
            cards.extend(view["cards"])
            timeline.extend(view["events"])
        totals = {tuple(row["group"]): row["reduction"] for row in counts}
        comments = defaultdict(int)
        for (run, _, kind), count in totals.items():
            if kind == "comment":
                comments[run] += count
        for card in cards:
            card["counts"] = {
                kind + "s": totals.get((card["run"], card["agent"], kind), 0) for kind in ("report", "comment")
            }
        cards.sort(key=lambda item: (item["ts"], item["id"]), reverse=True)
        timeline.sort(key=lambda item: (item["ts"], item["id"]), reverse=True)
        return {
            "projects": catalogue.entries(),
            "run": selection.run,
            "project": catalogue.sessions[selection.run]["project"] if selection.run else selection.project,
            "runs": selected,
            "comments": dict(comments),
            "cards": cards,
            "events": timeline[:LIMIT],
            "tasks": tasks,
            "execution_version": self.store.execution_version,
        }
