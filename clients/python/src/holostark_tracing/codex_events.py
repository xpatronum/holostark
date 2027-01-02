"""Project just one selected root turn or its attributed child turns from local JSONL."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, BinaryIO

from .privacy import KEY, SENSITIVE

_LIMIT = 4 * 1024 * 1024
_COUNTERS = ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_output_tokens")
_LINK = re.compile(r"(?i)\bhttps?://[^\s<>)]+")
_MARKUP = re.compile(
    r"(?i)</?(?:instructions|heartbeat|automation_id|system|developer|analysis)\b|[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]"
)
_PRIVATE = re.compile(r"(?i)(?:\b[A-Z]:[\\/]|(?<![:/\w])(?:~?/|\.\.?/))[^\s)]+")


def _json(raw: str | bytes) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _metadata(file: BinaryIO, *, stop: int | None = None) -> dict[str, str]:
    size = 128 * 1024
    line = _json(file.readline(min(size, stop) if stop is not None else size))
    data = line.get("payload")
    if line.get("type") != "session_meta" or not isinstance(data, dict):
        raise ValueError("Missing Codex session metadata")
    keys = ("id", "parent_thread_id", "agent_path", "agent_role")
    meta = {k: data[k] for k in keys if isinstance(data.get(k), str) and 0 < len(data[k]) <= 256}
    if not KEY.fullmatch(meta.get("id", "")):
        raise ValueError("Missing Codex thread")
    if "agent_role" in meta and not KEY.fullmatch(meta["agent_role"]):
        del meta["agent_role"]
    if (
        data.get("parent_thread_id") is not None
        or isinstance(data.get("source"), dict)
        and "subagent" in data["source"]
    ):
        if not KEY.fullmatch(meta.get("parent_thread_id", "")) or not re.fullmatch(
            r"/root(?:/[\w.-]+)+", meta.get("agent_path", "")
        ):
            raise ValueError("Incomplete Codex subagent metadata")
    return meta


def read_metadata(path: Path) -> dict[str, str]:
    with path.open("rb") as file:
        return _metadata(file)


def _timestamp(value: object) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo:
            ms = int(dt.timestamp() * 1000)
            if 0 <= ms < 253402300800000:
                return ms
    except (ValueError, OSError, OverflowError):
        pass
    return None


def _public(text: str) -> str:
    if len(text) > 8000 or SENSITIVE.search(text) or _MARKUP.search(text):
        return ""
    # Preserve indentation on the first Markdown line for the board's marker parser.
    return _PRIVATE.sub("…", _LINK.sub("…", text)).rstrip()


def _progress(p: dict) -> str:
    if p.get("type") == "message" and p.get("role") == "assistant" and p.get("status") == "completed":
        parts = p.get("content")
        if p.get("phase") == "commentary" and isinstance(parts, list):
            output = [v.get("text") for v in parts if isinstance(v, dict) and v.get("type") == "output_text"]
            return _public("\n".join(t for t in output if isinstance(t, str)))
    return ""


def _usage(raw: object) -> dict[str, int] | None:
    if not isinstance(raw, dict):
        return None
    usage = {k: raw[k] for k in _COUNTERS if k in raw}
    if any(type(n) is not int or not 0 <= n < 2**53 for n in usage.values()):
        return None
    if usage.get("input_tokens", -1) < usage.get("cached_input_tokens", 0):
        return None
    if usage.get("output_tokens", -1) < usage.get("reasoning_output_tokens", 0):
        return None
    return usage


@dataclass
class _Turn:
    execution: str
    started_ms: int
    parent: str | None = None
    seq: int = -1
    model: str | None = None
    usage: dict[str, int] | None = None

    def event(self, ts: int, kind: str = "status", state: str = "working", text: str = "") -> dict:
        self.seq += 1
        data = dict(
            execution=self.execution,
            parent=self.parent,
            seq=self.seq,
            model=self.model,
            usage=self.usage,
            ts=ts,
            kind=kind,
            state=state,
            text=text or None,
        )
        return {key: value for key, value in data.items() if value is not None}

    def measure(self, p: dict) -> bool:
        # Only cumulative turn counters. Thread totals include other work and token_count often repeats.
        usage = _usage(p.get("turn_token_usage"))
        if usage is None:
            return False
        previous = self.usage or {}
        usage = previous | usage
        if usage == previous or any(usage[k] < n for k, n in previous.items()):
            return False
        self.usage = usage
        model = p.get("model")
        if isinstance(model, str) and re.fullmatch(r"[\w.-]{1,100}", model) and not SENSITIVE.search(model):
            self.model = model
        return True


def _start(p: dict, ts: int, meta: dict[str, str], root: str) -> _Turn | None:
    turn, attr = p.get("turn_id"), p.get("turn_attribution")
    if not isinstance(turn, str) or not KEY.fullmatch(turn) or not isinstance(attr, dict):
        return None
    parent = attr.get("parent_turn_id")
    if "parent_thread_id" in meta:
        # A fork contains its ancestor's transcripts too. Only accept turns initiated by our direct parent.
        if not isinstance(parent, str) or not KEY.fullmatch(parent) or parent == turn:
            return None
        if attr.get("initiating_agent_path") != meta["agent_path"].rsplit("/", 1)[0]:
            return None
    elif parent is not None or turn != root:
        return None
    if attr.get("root_turn_id") != root or attr.get("turn_id") != turn:
        return None
    return _Turn(turn, ts, parent)


def _records(file: BinaryIO, offset: int, limit: int, *, stop: int | None = None) -> Iterator[dict]:
    # Leave an unfinished final record on disk. A record larger than the entire budget
    # is skipped in chunks. A nonzero initial offset can fall inside any UTF-8 character.
    size = os.fstat(file.fileno()).st_size
    if not 0 <= offset <= (size if stop is None else stop) <= size:
        raise ValueError("Invalid Codex log offset")
    file.seek(max(0, offset - 1))
    skip = offset > 0 and file.read(1) != b"\n"
    remaining = limit if stop is None else min(limit, stop - offset)
    while remaining:
        line = file.readline(remaining)
        if not line:
            break
        if not line.endswith(b"\n"):
            if not skip and len(line) < limit:
                file.seek(-len(line), os.SEEK_CUR)
            break
        if not skip:
            yield _json(line)
        remaining -= len(line)
        skip = False


# Only match a direct first call. Searching arbitrary JavaScript would mistake examples,
# quoted commands or dead branches for invocations. Never capture the argument expression.
_FIRST_CALL = re.compile(
    r'\s*(?:// @exec: *\{[ \w":,]*\}\r?\n\s*)?'
    r"(?:(?:const|let|var)\s+[\w$]+\s*=\s*)?(?:(?:text|image|audio|generatedImage)\s*\(\s*)?"
    r"(?:\(\s*)?await\s+tools\.(exec_command|write_stdin|apply_patch|view_image|web__run|clock__curr_time|"
    r"list_mcp_resources|list_mcp_resource_templates|read_mcp_resource|image_gen__imagegen)\s*\("
)


def _span(identifier: str) -> str:
    return sha256(identifier.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def _outcome(p: dict) -> str:
    # Receiving a response says nothing about the success of an action. Never inspect stdout.
    status = p.get("status")
    if status in ("cancelled", "canceled"):
        return "cancelled"
    if status == "denied":
        return "denied"
    if status in ("error", "failed") or p.get("success") is False or p.get("is_error") is True:
        return "error"
    if status in ("ok", "success") or p.get("success") is True:
        return "ok"
    return "received"


def _tool(p: dict) -> dict | None:
    call = p.get("call_id")
    if not isinstance(call, str) or not call:
        return None
    if p.get("type") in ("function_call_output", "custom_tool_call_output"):
        return dict(kind="tool.result", span_id=_span(call), outcome=_outcome(p))
    if p.get("type") not in ("function_call", "custom_tool_call"):
        return None
    namespace, name = p.get("namespace"), p.get("name")
    if not isinstance(name, str) or not KEY.fullmatch(name):
        return None
    if namespace is not None and (not isinstance(namespace, str) or not KEY.fullmatch(namespace)):
        return None
    tool = f"{namespace}.{name}" if namespace else name
    if not KEY.fullmatch(tool) or SENSITIVE.search(tool):
        return None
    event = dict(kind="tool.start", span_id=_span(call), tool=tool)
    if tool in ("exec", "functions.exec") and p["type"] == "custom_tool_call":
        source = p.get("input")
        if isinstance(source, str) and (match := _FIRST_CALL.match(source, 0, 1024)):
            event["label"] = f"tools.{match[1]}"
    return event


def _activity(p: dict, execution: str, position: int) -> dict | None:
    kind = p.get("type")
    if kind == "context_compacted":
        return dict(kind="context.compacted", span_id=_span(f"context:{execution}:{position}"))
    if kind == "sub_agent_activity":
        call, target = p.get("event_id"), p.get("agent_thread_id")
        if not isinstance(call, str) or not call or not isinstance(target, str) or not KEY.fullmatch(target):
            return None
        if p.get("kind") in ("started", "interacted"):
            relation = "spawn" if p["kind"] == "started" else "message"
            return dict(kind="agent.link", span_id=_span(call), relation=relation, target_thread=target)
    if kind == "patch_apply_end" and p.get("turn_id") == execution:
        call, changes = p.get("call_id"), p.get("changes")
        if not isinstance(call, str) or not call or not isinstance(changes, dict):
            return None
        outcome = _outcome(p)
        if outcome not in ("ok", "error"):
            return None
        return dict(kind="patch.end", span_id=_span(call), outcome=outcome, files=[], hidden_files=len(changes))
    return None


def _trace(record: str, p: dict, execution: str, position: int, seen: set[str]) -> dict | None:
    if record == "response_item":
        return _tool(p)
    if record == "event_msg":
        return _activity(p, execution, position)
    if record != "token_usage_record":
        return None
    response = p.get("response_id")
    counts = _usage(p.get("usage"))
    if not isinstance(response, str) or not response or counts is None:
        return None
    span = _span(response)
    if span in seen:
        return None
    seen.add(span)
    event = dict(kind="model.usage", span_id=span, usage=counts)
    model = p.get("model")
    if isinstance(model, str) and re.fullmatch(r"[\w.-]{1,100}", model) and not SENSITIVE.search(model):
        event["model"] = model
    return event


def read_events(
    path: Path,
    cursor: dict | None = None,
    *,
    root_turn_id: str,
    messages: bool = False,
    traces: bool = False,
    children: bool = False,
    limit: int = _LIMIT,
    stop: int | None = None,
) -> tuple[list[dict], dict]:
    """Read one bounded slice. Activity and traces use separate acknowledged positions."""
    if not KEY.fullmatch(root_turn_id) or not 0 < limit <= _LIMIT or (stop is not None and stop < 0):
        raise ValueError("Invalid turn or read range")
    events: list[dict] = []
    with path.open("rb") as file:
        meta = _metadata(file, stop=stop)
        scope = {"thread": meta["id"], "root": root_turn_id, "traces": traces}
        if cursor and cursor.get("scope") != scope:
            raise ValueError("Checkpoint belongs to another source")
        if cursor and cursor.get("complete"):
            return events, cursor
        offset = cursor["offset"] if cursor else file.tell()
        turn = _Turn(**cursor["turn"]) if cursor and cursor.get("turn") else None
        seen = set(cursor.get("seen", [])) if cursor else set()
        spawned = set(cursor.get("spawned", [])) if cursor else set()
        interacted = set(cursor.get("interacted", [])) if cursor else set()
        complete = False
        for row in _records(file, offset, limit, stop=stop):
            p, record = row.get("payload"), row.get("type")
            if not isinstance(record, str) or not isinstance(p, dict) or p.get("thread_id", meta["id"]) != meta["id"]:
                continue
            kind, ts = p.get("type"), _timestamp(row.get("timestamp"))
            if record == "event_msg" and kind == "task_started":
                if turn:
                    if p.get("turn_id") == turn.execution:
                        continue
                    if not traces:
                        events.append(turn.event(ts or turn.started_ms, "final", "stopped"))
                    if turn.execution == root_turn_id:
                        complete, turn = True, None
                        break
                turn = _start(p, ts, meta, root_turn_id) if ts is not None else None
                seen.clear()
                if turn and not traces:
                    events.append(turn.event(turn.started_ms))
                continue
            if not turn or ts is None or p.get("turn_id", turn.execution) != turn.execution:
                continue
            if (
                record == "event_msg"
                and kind in ("task_complete", "turn_aborted")
                and p.get("turn_id") == turn.execution
            ):
                done = kind == "task_complete"
                if not traces:
                    last = p.get("last_agent_message")
                    text = _public(last) if messages and done and not turn.parent and isinstance(last, str) else ""
                    events.append(turn.event(ts, "final", "done" if done else "stopped", text))
                complete = turn.execution == root_turn_id
                turn = None
                seen.clear()
                if complete:
                    break
                continue
            if record == "token_usage_record" and (
                p.get("thread_id") != meta["id"] or p.get("turn_id") != turn.execution
            ):
                continue
            if children and record == "event_msg" and kind == "sub_agent_activity":
                target = p.get("agent_thread_id")
                if p.get("kind") in ("started", "interacted") and isinstance(target, str) and KEY.fullmatch(target):
                    (spawned if p["kind"] == "started" else interacted).add(target)
            if traces:
                event = _trace(record, p, turn.execution, file.tell(), seen)
                if event:
                    events.append(dict(execution=turn.execution, ts=ts, **event))
            elif record == "token_usage_record" and turn.measure(p):
                events.append(turn.event(ts))
            elif messages and not turn.parent and record == "response_item" and (text := _progress(p)):
                events.append(turn.event(ts, "progress", text=text))
        return events, {
            "scope": scope,
            "offset": file.tell(),
            "turn": asdict(turn) if turn else None,
            "complete": complete,
            "seen": sorted(seen),
            "spawned": sorted(spawned),
            "interacted": sorted(interacted - spawned),
        }
