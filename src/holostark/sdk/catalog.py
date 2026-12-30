"""Trusted manifests. Discovery and controls never import or start an agent."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from ..agent import AgentState
from .files import read_json, write_json

MAX_AGENTS = 24
HISTORY_LIMIT = 16
_IDENTIFIER = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,79}")
_PUBLIC_STATES = ("working", "done", "blocked", "stopped")


def identifier(value: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(
            "Use 1–80 letters (A-Z), digits, underscores, dots or dashes. Start with a letter, digit or underscore."
        )
    return value


@dataclass(frozen=True)
class AgentSpec:
    """Metadata and control files. Inspecting them never imports agent code."""

    directory: Path
    run: str
    title: str

    def __post_init__(self):
        identifier(self.agent)
        identifier(self.run)
        if (
            not isinstance(self.title, str)
            or not 1 <= len(self.title) <= 80
            or self.title != self.title.strip()
            or not self.title.isprintable()
        ):
            raise ValueError("Choose a one-line agent title of 1–80 characters")

    @property
    def agent(self) -> str:
        return self.directory.name

    @classmethod
    def load(cls, root: Path, name: str) -> AgentSpec:
        directory = root / identifier(name)
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"Unknown agent {name}. Run 'holostark-agent list'.")
        manifest = read_json(directory / "agent.json")
        if set(manifest) != {"run", "title"}:
            raise ValueError(f"Expected run and title in {name}/agent.json")
        return cls(directory, **manifest)

    @property
    def paused(self) -> bool:
        return (self.directory / ".paused").exists()

    def require_current(self) -> None:
        """A console binding is valid only for the manifest it approved."""
        root = self.directory.parent
        if root.is_symlink() or self != self.load(root, self.agent):
            raise ValueError("Agent manifest changed. Reload the agent directory.")

    @contextmanager
    def claim(self) -> Iterator[bool]:
        """One process per agent. A crash releases the kernel lock."""
        import fcntl

        self.require_current()
        with (self.directory / ".run.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield not self.paused

    def status(self) -> AgentState:
        import fcntl

        try:
            self.require_current()
        except (ValueError, OSError):
            return AgentState.UNAVAILABLE
        running = False
        try:
            with (self.directory / ".run.lock").open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except FileNotFoundError:
            pass
        except BlockingIOError:
            running = True
        if self.paused:
            return AgentState.STOPPING if running else AgentState.PAUSED
        return AgentState.RUNNING if running else AgentState.ENABLED

    def pause(self) -> AgentState:
        self.require_current()
        (self.directory / ".paused").touch(mode=0o600)
        return self.status()

    def resume(self) -> AgentState:
        self.require_current()
        (self.directory / ".paused").unlink(missing_ok=True)
        return self.status()

    def journal(self) -> tuple[list[dict], list[dict]]:
        """One atomic file. Older versions only wrote the public event list."""
        self.require_current()
        path = self.directory / ".history.json"
        if not path.exists():
            return [], []
        # Sixteen events plus sixteen run summaries can exceed 64 KiB in UTF-8.
        data = read_json(path, max_kib=128)
        if (data.get("run"), data.get("agent")) != (self.run, self.agent):
            return [], []
        rows = data.get("events")
        if not isinstance(rows, list) or len(rows) > HISTORY_LIMIT:
            raise ValueError("Invalid agent history")
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"note", "ts", "state"}:
                raise ValueError("Invalid agent event")
            note, ts = row["note"], row["ts"]
            if (
                not isinstance(note, str)
                or not 1 <= len(note) <= 500
                or type(ts) is not int
                or not 0 <= ts <= 8_640_000_000_000_000
                or row["state"] not in _PUBLIC_STATES
            ):
                raise ValueError("Invalid local status")
        runs = data.get("runs", [])
        if not isinstance(runs, list) or len(runs) > HISTORY_LIMIT:
            raise ValueError("Invalid run history")
        for item in runs:
            if (
                not isinstance(item, dict)
                or set(item) != {"execution", "started_ms", "updated_ms", "state", "note"}
                or not isinstance(item["execution"], str)
                or not re.fullmatch(r"[a-f0-9]{32}", item["execution"])
                or type(item["started_ms"]) is not int
                or type(item["updated_ms"]) is not int
                or not 0 <= item["started_ms"] <= item["updated_ms"] <= 8_640_000_000_000_000
                or item["state"] not in _PUBLIC_STATES
                or not isinstance(item["note"], str)
                or not 1 <= len(item["note"]) <= 500
            ):
                raise ValueError("Invalid run summary")
        return rows, runs

    def history(self) -> list[dict]:
        if self.status() == AgentState.UNAVAILABLE:
            return []
        return self.journal()[0]


def discover(root: Path) -> dict[str, AgentSpec]:
    agents = {}
    for manifest in sorted(root.glob("*/agent.json")):
        name = manifest.parent.name
        if len(agents) == MAX_AGENTS:
            raise ValueError(f"Use at most {MAX_AGENTS} agents per directory")
        agents[name] = AgentSpec.load(root, name)
    return agents


BASIC = """from src.holostark.sdk import LocalAgent


class Agent(LocalAgent):
    def check(self) -> str:
        self.progress("Checking project")
        return "Hello from " + self.spec.agent
"""

TELEGRAM = """from src.holostark.sdk import LocalAgent
from src.holostark.sdk.telegram import ChannelMonitor


class Agent(LocalAgent):
    def check(self) -> str:
        monitor = ChannelMonitor.from_directory(self.directory)
        self.progress("Reading sample posts" if monitor.mode == "sample" else "Polling Telegram")
        return monitor.check()
"""


def create(root: Path, name: str, run: str, title: str, template: str) -> AgentSpec:
    spec = AgentSpec(root / identifier(name), run, title)
    if template not in ("basic", "telegram"):
        raise ValueError("Unknown template")
    current = discover(root)
    if len(current) >= MAX_AGENTS:
        raise ValueError(f"Use at most {MAX_AGENTS} agents per directory")
    if any(item.run == run and item.title == title for item in current.values()):
        raise ValueError("Choose a unique agent title in this channel")
    try:
        spec.directory.mkdir(mode=0o700, parents=True)
    except FileExistsError:
        raise ValueError(f"{name} already exists. Choose a new name.") from None
    code = TELEGRAM if template == "telegram" else BASIC
    (spec.directory / "agent.py").write_text(code, encoding="utf-8")
    if template == "telegram":
        (spec.directory / "bot.token").touch(mode=0o600, exist_ok=False)
        write_json(
            spec.directory / "channels.json",
            {"mode": "sample", "channels": ["@demo_news"], "keywords": ["python", "release"]},
        )
    # Write the discovery marker last so readers never see a half-built example.
    write_json(spec.directory / "agent.json", {"run": spec.run, "title": spec.title})
    return spec
