"""Observe explicitly selected local Codex turns and checkpoint acknowledged updates."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sqlite3
import tempfile
import tomllib
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Self

import httpx
from filelock import FileLock
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from .codex_events import read_events, read_metadata
from .privacy import public_key, public_metadata
from .workspace import DEFAULT_PORT, HoloStarkBoard

Key = Annotated[str, AfterValidator(public_key)]
Title = Annotated[str, Field(min_length=1, max_length=140), AfterValidator(public_metadata)]
_ERRORS = (ValueError, TypeError, KeyError, RuntimeError, OSError, sqlite3.Error, httpx.HTTPError)


class Record(BaseModel):
    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", hide_input_in_errors=True, str_strip_whitespace=True
    )


class Source(Record):
    run: Key
    agent: Key
    title: Title
    path: str
    root_turn_id: Key
    role: Annotated[str, AfterValidator(public_metadata)] = Field(default="Codex", min_length=1, max_length=80)
    children: bool = False
    traces: bool = False
    messages: bool = False
    labels: dict[str, Title] = Field(default_factory=dict)

    @model_validator(mode="after")
    def selector(self) -> Self:
        if not Path(self.path).is_absolute() or not self.path.endswith(".jsonl"):
            raise ValueError("Expected an absolute local path to a session")
        return self

    def checkpoint(self, folder: Path) -> Path:
        identity = [self.path, self.run, self.agent, self.root_turn_id]
        return folder / (sha256(json.dumps(identity).encode()).hexdigest() + ".json")


class Sources(Record):
    sources: list[Source]


def _alias(identifier: str) -> str:
    return sha256(identifier.encode()).hexdigest()[:32]


def _execution(identifier: str) -> str:
    return "codex-" + _alias(identifier)


def _linked_children(source: Source, cursor: dict) -> dict[str, Source]:
    """Open child files only when both the selected turn and local spawn index name that edge."""
    links = cursor["spawned"] + cursor["interacted"]
    if not links:
        return {}
    sessions = next((p for p in Path(source.path).resolve().parents if p.name == "sessions"), None)
    if not sessions:
        raise ValueError("Selected session is outside Codex")
    parent = _scope(source, cursor)
    database = sessions.parent / "state_5.sqlite"
    result: dict[str, Source] = {}
    query = """SELECT t.rollout_path FROM thread_spawn_edges AS e
               JOIN threads AS t ON t.id = e.child_thread_id WHERE e.parent_thread_id = ? AND t.id = ?"""
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
        for thread in links:
            row = conn.execute(query, (parent, thread)).fetchone()
            if not row or not row[0]:
                continue
            child = Path(row[0]).resolve()
            if not child.is_relative_to(sessions) or child.suffix != ".jsonl" or not child.is_file():
                continue
            try:
                metadata = read_metadata(child)
            except (OSError, ValueError):
                # The index can be committed before the first full metadata line.
                continue
            if metadata.get("parent_thread_id") != parent or metadata.get("id") != thread:
                continue
            name = "agent-" + _alias(thread)[:12]
            result[thread] = Source(
                run=source.run,
                root_turn_id=source.root_turn_id,
                path=str(child),
                agent=name,
                children=True,
                title=source.labels.get(metadata["agent_path"], name),
            )
    return result


def _load(path: Path) -> dict[str, Any]:
    try:
        state = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}
    if not isinstance(state, dict):
        raise ValueError("Invalid observer checkpoint")
    return state


def _save(path: Path, cursor: dict[str, Any]) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        file.write(json.dumps(cursor).encode())
    os.replace(file.name, path)


@dataclass
class _Batch:
    events: list[dict[str, Any]]
    cursor: dict[str, Any]
    changed: bool = False
    drained: bool = False


def _read(source: Source, checkpoint: Path) -> _Batch:
    cursor = _load(checkpoint)
    path = Path(source.path)
    if cursor and (cursor.get("complete") or path.stat().st_size == cursor.get("offset")):
        return _Batch([], cursor, drained=not cursor.get("turn"))
    events, after = read_events(
        path, cursor, root_turn_id=source.root_turn_id, messages=source.messages, children=source.children
    )
    after["acknowledged"] = bool(events or cursor.get("acknowledged"))
    drained = not after["turn"] and after["offset"] == path.stat().st_size
    return _Batch(events, after, cursor != after, drained)


async def forward(source: Source, folder: Path, board: HoloStarkBoard) -> _Batch:
    """Commit a byte position only after the whole batch has been acknowledged."""
    checkpoint = source.checkpoint(folder)
    batch = await asyncio.to_thread(_read, source, checkpoint)
    for event in batch.events:
        event["execution"] = _execution(event["execution"])
        if "parent" in event:
            event["parent"] = _execution(event["parent"])
        await board.activity(
            {**event, "run": source.run, "agent": source.agent, "title": source.title, "role": source.role}
        )
    if batch.changed:
        await asyncio.to_thread(_save, checkpoint, batch.cursor)
    return batch


async def _children(source: Source, cursor: dict[str, Any], folder: Path, board: HoloStarkBoard) -> int:
    if cursor.get("children_done"):
        return 0
    queue = [cursor]
    seen = {_scope(source, cursor)}
    count = 0
    ready = True
    for parent in queue:
        children = await asyncio.to_thread(_linked_children, source, parent)
        # A spawn may reach the root before the child file or spawn edge exists.
        # Interactions can also target peers and must never hold this tree open.
        if not set(parent["spawned"]).issubset(children):
            ready = False
        for thread, child in children.items():
            if thread in seen:
                continue
            seen.add(thread)
            try:
                batch = await forward(child, folder, board)
                count += len(batch.events)
                ready &= batch.drained and batch.cursor.get("acknowledged", False)
                if batch.cursor.get("acknowledged"):
                    queue.append(batch.cursor)
            except _ERRORS as error:
                ready = False
                logging.warning("Activity child unavailable (%s)", type(error).__name__)
    if cursor["complete"] and ready:
        cursor["children_done"] = True
        await asyncio.to_thread(_save, source.checkpoint(folder), cursor)
    return count


async def collect(sources: list[Source], folder: Path, board: HoloStarkBoard) -> int:
    """A broken or disconnected source cannot stop another project."""
    count = 0
    for source in sources:
        try:
            batch = await forward(source, folder, board)
            count += len(batch.events)
            if source.children and batch.cursor.get("acknowledged"):
                count += await _children(source, batch.cursor, folder, board)
        except _ERRORS as error:
            logging.warning("Activity source unavailable (%s)", type(error).__name__)
    return count


def _scope(source: Source, activity: dict) -> str:
    scope = activity["scope"]
    if scope["root"] != source.root_turn_id or scope["traces"]:
        raise ValueError("Mismatched observer scope")
    return scope["thread"]


def _members(source: Source, folder: Path) -> tuple[dict[str, tuple[Source, dict]], bool]:
    activity = _load(source.checkpoint(folder))
    if not activity.get("acknowledged"):
        return {}, False
    members = {_scope(source, activity): (source, activity)}
    if not source.children:
        return members, activity["complete"]

    ready = activity.get("children_done", False)
    queue = [activity]
    for parent in queue:
        try:
            children = _linked_children(source, parent)
        except _ERRORS:
            # Keep forwarding the root even when the child index is temporarily unavailable.
            ready = False
            continue
        for thread, child in children.items():
            if thread in members:
                continue
            state = _load(child.checkpoint(folder))
            if state.get("acknowledged") and _scope(child, state) == thread:
                members[thread] = (child, state)
                queue.append(state)
        # A child file can disappear between the two independent readers.
        if not set(parent["spawned"]).issubset(members):
            ready = False
    return members, ready


@dataclass
class _Chunk:
    path: Path
    events: list[dict]
    cursor: dict
    changed: bool


def _read_traces(source: Source, cursor: dict, state: dict) -> tuple[list[dict], dict]:
    scope = state["scope"] | {"traces": True}
    if cursor and cursor.get("scope") != scope:
        raise ValueError("Trace checkpoint belongs to a different source")
    stop = state["offset"]
    if cursor.get("offset", 0) > stop:
        raise ValueError("Activity checkpoint moved backwards")
    if cursor.get("offset") == stop:
        return [], cursor.copy()
    events, after = read_events(
        Path(source.path),
        cursor or None,
        traces=True,
        root_turn_id=source.root_turn_id,
        stop=stop,
    )
    if after["scope"] != scope:
        raise ValueError("Codex session changed")
    return events, after


def _prepare(source: Source, folder: Path, traces: Path) -> list[_Chunk]:
    root_path = source.checkpoint(traces)
    saved = _load(root_path)
    if saved.get("closed"):
        return []
    members, closed = _members(source, folder)
    if not members:
        return []
    root = next(iter(members))
    names = {_alias(thread): child.agent for thread, (child, _) in members.items()}
    drained = closed
    batches: list[_Chunk] = []
    for thread, (child, state) in members.items():
        path = child.checkpoint(traces)
        cursor = saved if thread == root else _load(path)
        events, after = _read_traces(child, cursor, state)
        # A parent can emit a spawn before the child's first activity receipt.
        # Keep unresolved links locally until the child arrives or the tree closes.
        resolved, pending = [], []
        for event in [*(item.copy() for item in cursor.get("pending", [])), *events]:
            if event["kind"] == "agent.link":
                target = _alias(event.pop("target_thread")) if "target_thread" in event else event.pop("alias")
                if target not in names:
                    if source.children and not closed:
                        pending.append(dict(event, alias=target))
                    continue
                event["target"] = names[target]
                if target == _alias(root):
                    event["target_execution"] = _execution(source.root_turn_id)
            resolved.append(event)
        if pending:
            after["pending"] = pending
        else:
            after.pop("pending", None)
        batches.append(_Chunk(path, resolved, after, after != cursor))
        drained = drained and after.get("offset") == state["offset"]
    if drained:
        # Commit the root last. A lost child receipt must keep the tree open.
        batches[0].cursor["closed"] = True
        batches[0].changed = True
    return batches[::-1]


async def collect_traces(sources: list[Source], folder: Path, board: HoloStarkBoard) -> int:
    """Advance a separate cursor only after every batch receipt for that file."""
    enabled = [source for source in sources if source.traces]
    if not enabled:
        return 0
    traces = folder / "traces"
    await asyncio.to_thread(traces.mkdir, mode=0o700, exist_ok=True)
    count = 0
    for source in enabled:
        try:
            for batch in await asyncio.to_thread(_prepare, source, folder, traces):
                groups: dict[str, list[dict]] = defaultdict(list)
                for event in batch.events:
                    groups[event.pop("execution")].append(event)
                for execution, items in groups.items():
                    for index in range(0, len(items), 128):
                        await board.trace(source.run, _execution(execution), items[index : index + 128])
                if batch.changed:
                    await asyncio.to_thread(_save, batch.path, batch.cursor)
                count += len(batch.events)
        except _ERRORS as error:
            logging.warning("Trace source unavailable (%s)", type(error).__name__)
    return count


def _sources(config: Path) -> list[Source]:
    with config.open("rb") as f:
        return Sources.model_validate(tomllib.load(f)).sources


async def follow(config: Path, folder: Path, port: int = DEFAULT_PORT) -> None:
    """Follow a local selection. One writer owns the checkpoint directory at a time."""
    await asyncio.to_thread(folder.mkdir, mode=0o700, parents=True, exist_ok=True)
    with FileLock(folder / "lock", timeout=0):
        async with HoloStarkBoard(port) as board:
            while True:
                try:
                    sources = await asyncio.to_thread(_sources, config)
                    await collect(sources, folder, board)
                    await collect_traces(sources, folder, board)
                except _ERRORS as error:
                    logging.warning("Observer unavailable (%s)", type(error).__name__)
                await asyncio.sleep(4)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="Local TOML file selecting root turns")
    parser.add_argument("--state", type=Path, required=True, help="Private directory for observer checkpoints")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Local console port")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        _sources(args.config)
        asyncio.run(follow(args.config, args.state, args.port))
    except _ERRORS as error:
        parser.error(f"Cannot start observer ({type(error).__name__})")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
