"""Publish a small allowlisted Codex event to HoloStar's local inbox."""

import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import uuid


EVENTS = frozenset({
    "SessionStart", "SessionEnd", "UserPromptSubmit", "SubagentStart",
    "SubagentStop", "Stop", "Interrupt",
})
VOICE_STAGES = (
    "inspect", "done", "blocked", "interrupted",
    "tool_started", "tool_completed", "subagent_started", "approval_required",
)
ROLES = frozenset({
    "default", "worker", "explorer", "researcher", "architect",
    "engineer", "critic", "experimenter", "audio-evaluator",
})
TOOLS = frozenset({"Bash", "apply_patch", "exec_command", "write_stdin", "view_image", "web_search"})
IDENTIFIER = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
MAX_BYTES = 8 * 1024 * 1024


def identifier(value):
    return value.lower() if isinstance(value, str) and IDENTIFIER.fullmatch(value) else ""


def metadata(payload):
    if not isinstance(payload, dict):
        return None
    event = payload.get("hook_event_name")
    thread = identifier(payload.get("session_id"))
    if not thread or not isinstance(event, str) or event not in EVENTS:
        return None
    # Subagent events use the parent's session_id and the child's agent_id.
    role = payload.get("agent_type")
    tool = payload.get("tool_name")
    return {
        "id": uuid.uuid4().hex,
        "at": time.time_ns() // 1_000_000,
        "event": event,
        "thread": thread,
        "turn": identifier(payload.get("turn_id")),
        "agent": identifier(payload.get("agent_id")),
        "role": role if isinstance(role, str) and role in ROLES else "",
        "tool": tool if isinstance(tool, str) and tool in TOOLS else "",
    }


def publish(record, inbox):
    inbox.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=inbox, prefix=".event-", delete=False) as tmp:
        try:
            tmp.write(json.dumps(record, separators=(",", ":")).encode())
            tmp.close()
            os.replace(tmp.name, inbox / (record["id"] + ".json"))
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def main():
    os.umask(0o077)
    try:
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
        if len(raw) <= MAX_BYTES:
            record = metadata(json.loads(raw))
            if record:
                root = os.environ.get("HOLOSTAR_INBOX") or Path.home() / ".local/state/holostar/inbox"
                publish(record, Path(root))
    except Exception:
        # Observability must not block a turn or echo a private payload to stderr.
        pass
    # Both Stop and SubagentStop expect JSON on successful exit.
    print("{}")


if __name__ == "__main__":
    main()
