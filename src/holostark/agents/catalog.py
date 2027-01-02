"""Trusted manifests. Discovery and controls never import or start an agent."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from ..agent import AgentState
from .files import read_bytes, read_json

MAX_AGENTS = 24
HISTORY_LIMIT = 16
_IDENTIFIER = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,79}")
_PUBLIC_STATES = ("working", "done", "blocked", "stopped")
YAML_SUFFIXES = (".yaml", ".yml")


def identifier(value: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(
            "Use 1–80 letters (A-Z), digits, underscores, dots or dashes. "
            "Start with a letter, digit or underscore."
        )
    return value


def _manifest(root: Path, name: str) -> Path:
    files = [root / f"{name}{suffix}" for suffix in YAML_SUFFIXES]
    legacy = root / name / "agent.json"
    found = [path for path in (*files, legacy) if path.is_file() or path.is_symlink()]
    if len(found) > 1:
        raise ValueError(f"Multiple manifests for {name}. Keep one per agent ID.")
    if not found or (found[0] == legacy and legacy.parent.is_symlink()):
        raise ValueError(f"Unknown agent {name}. Run 'holostark-agent list'.")
    return found[0]


@dataclass(frozen=True)
class AgentSpec:
    """Metadata and control files. Inspecting them never imports agent code."""

    directory: Path
    run: str
    title: str
    yaml_path: Path | None = None
    yaml_revision: str | None = field(default=None, repr=False)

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
        return self.yaml_path.stem if self.yaml_path else self.directory.name

    @property
    def revision(self) -> str:
        # A class manifest contains exactly two fields. Ignore JSON formatting changes.
        return self.yaml_revision or sha256(f"{self.run}\0{self.title}".encode()).hexdigest()

    @property
    def root(self) -> Path:
        return self.directory if self.yaml_path else self.directory.parent

    @property
    def manifest(self) -> Path:
        return self.yaml_path or self.directory / "agent.json"

    def state_file(self, name: str) -> Path:
        # Flat manifests share a parent. Never let them share a lock, pause or journal.
        prefix = f".{self.agent}." if self.yaml_path else "."
        path = self.directory / (prefix + name)
        if self.directory.is_symlink() or path.is_symlink():
            raise ValueError("Expected a regular agent state file")
        return path

    @classmethod
    def from_file(cls, path: str | Path) -> AgentSpec:
        path = Path(path).expanduser()
        if path.suffix not in YAML_SUFFIXES:
            raise ValueError("Expected a .yaml or .yml agent manifest")
        root = path.parent.resolve()
        spec = cls.load(root, path.stem)
        if spec.yaml_path != root / path.name:
            raise ValueError("Agent manifest not found")
        return spec

    @classmethod
    def load(cls, root: Path, name: str) -> AgentSpec:
        path = _manifest(root, identifier(name))
        if path.suffix in YAML_SUFFIXES:
            from .manifest import AgentManifest

            path = path.absolute()
            config, revision = AgentManifest.read(path)
            return cls(path.parent, config.run, config.title, path, revision)
        manifest = read_json(path)
        if set(manifest) != {"run", "title"}:
            raise ValueError(f"Expected run and title in {name}/agent.json")
        return cls(path.parent, **manifest)

    @property
    def paused(self) -> bool:
        return self.state_file("paused").exists()

    def require_current(self) -> None:
        """A console binding is valid only for the manifest it approved."""
        if not self.root.is_symlink():
            if self.yaml_path:
                # Status polling never has to parse private settings or import code.
                if (
                    _manifest(self.root, self.agent) == self.yaml_path
                    and sha256(read_bytes(self.yaml_path)).hexdigest() == self.revision
                ):
                    return
            elif self == self.load(self.root, self.agent):
                return
        raise ValueError("Agent manifest changed. Reload the agent directory.")

    @contextmanager
    def claim(self) -> Iterator[bool]:
        """One process per agent. A crash releases the kernel lock."""
        import fcntl

        self.require_current()
        with self.state_file("run.lock").open("a") as lock:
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
            lock_path = self.state_file("run.lock")
            paused = self.state_file("paused")
        except (ValueError, OSError):
            return AgentState.UNAVAILABLE
        running = False
        try:
            with lock_path.open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except FileNotFoundError:
            pass
        except BlockingIOError:
            running = True
        if paused.exists():
            return AgentState.STOPPING if running else AgentState.PAUSED
        return AgentState.RUNNING if running else AgentState.ENABLED

    def pause(self) -> AgentState:
        self.require_current()
        self.state_file("paused").touch(mode=0o600)
        return self.status()

    def resume(self) -> AgentState:
        self.require_current()
        self.state_file("paused").unlink(missing_ok=True)
        return self.status()

    def journal(self) -> tuple[list[dict], list[dict]]:
        self.require_current()
        return self._read_journal()

    def running_journal(self, execution: str | None) -> tuple[list[dict], list[dict]]:
        """An admitted pass may finish after a manifest edit, but only under its own ID."""
        events, runs = self._read_journal()
        if not runs or runs[0]["execution"] != execution or runs[0]["state"] != "working":
            raise ValueError("Worker no longer owns this execution")
        return events, runs

    def _read_journal(self) -> tuple[list[dict], list[dict]]:
        """One atomic file. Older versions only wrote the public event list."""
        path = self.state_file("history.json")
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


def discover(root: Path, *, exclude: frozenset[str] = frozenset()) -> dict[str, AgentSpec]:
    names = {path.parent.name for path in root.glob("*/agent.json")}
    for suffix in YAML_SUFFIXES:
        names.update(path.stem for path in root.glob(f"*{suffix}") if path.is_file())
    if len(names) > MAX_AGENTS:
        raise ValueError(f"Use at most {MAX_AGENTS} agents per directory")
    agents = {name: AgentSpec.load(root, name) for name in sorted(names - exclude)}
    if len({(spec.run, spec.title) for spec in agents.values()}) != len(agents):
        raise ValueError("Choose a unique agent title in each channel")
    return agents
