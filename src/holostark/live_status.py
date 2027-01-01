"""Local, read-only supplements to the existing board changefeed."""

from pathlib import Path

from .live_limits import LiveLimits
from .live_project import LiveProject


class LiveStatus:
    def __init__(self, roots: dict[str, str], *, sources: str | None = None):
        self.limits = LiveLimits(Path(sources) if sources else None)
        self.projects = {key: LiveProject(Path(root)) for key, root in roots.items()}

    def snapshot(self, project: str | None) -> dict:
        # A global overview may show the one unambiguous roadmap. Never mix projects.
        if project is None and len(self.projects) == 1:
            project = next(iter(self.projects))
        source = self.projects.get(project)
        return {
            "limits": self.limits.snapshot(),
            "project": project if source else None,
            **(source.snapshot() if source else {"roadmap": None}),
        }
