"""Local board statistics. Only numeric series and labels cross the screen boundary."""
import time
from collections import Counter, defaultdict
from dataclasses import dataclass

from .board import Workspace
from .errors import ProviderError


@dataclass(frozen=True)
class BoardAnalytics:
    workspace: Workspace
    sampled_ms: int

    @classmethod
    def capture(cls, workspace: Workspace):
        return cls(workspace, time.time_ns() // 1_000_000)

    @classmethod
    def native_report(cls, page: dict, project: str = "") -> dict:
        """Match the native roster without including public log messages in the voice tool."""
        runs = page.get("activity", [])
        reporting = {(row["run"], row["agent"]) for row in runs}
        cards = [card for card in page["cards"] if (card["run"], card.get("agent")) not in reporting]
        cards.extend({"run": row["run"], "callsign": row["agent"], "role": "", "title": "",
                      "state": row["state"], "ts": row["ts"]} for row in runs)
        workspace = Workspace.model_validate({
            "projects": page["projects"], "cards": cards,
            "tasks": [task for task in page["tasks"] if not task.get("question_key")],
        })
        report = cls.capture(workspace).report(project)
        channels = {c.run for p in workspace.projects if not project or p.id == project for c in p.chats}
        usage = [row for row in page.get("usage", []) if row["run"] in channels]
        if usage:
            report["usage"] = {key: sum(row[key] for row in usage)
                               for key in ("executions", "measured", "input_tokens", "output_tokens")}
        return report

    def report(self, project: str = "") -> dict:
        selected = [p for p in self.workspace.projects if not project or p.id == project]
        if project and not selected:
            raise ProviderError("Проект не найден. Обновите экран.")
        channels = {c.run: p.id for p in selected for c in p.chats}
        counts = defaultdict(Counter)
        tasks = Counter()
        agents = Counter()
        latest = 0
        for items, totals, kind in ((self.workspace.tasks, tasks, "tasks"), (self.workspace.cards, agents, "agents")):
            for item in items:
                if item.run not in channels:
                    continue
                totals[item.state] += 1
                counts[channels[item.run], kind][item.state] += 1
                latest = max(latest, item.ts)
        return {
            "sampled_ms": self.sampled_ms, "latest_ms": latest,
            "project": project, "title": selected[0].title if project else "Все проекты",
            "channels": len(channels), "agents": dict(agents), "tasks": dict(tasks),
            "completed_percent": round(100 * tasks["done"] / tasks.total()) if tasks else None,
            "projects": [
                {"id": p.id, "title": p.title, "agents": dict(counts[p.id, "agents"]),
                 "tasks": dict(counts[p.id, "tasks"])}
                for p in selected
            ],
        }
