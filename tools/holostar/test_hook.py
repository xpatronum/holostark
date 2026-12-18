"""Exercise the same isolated hook interpreter that Codex invokes."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid


HERE = Path(__file__).resolve().parent
THREAD = str(uuid.uuid4())
TURN = str(uuid.uuid4())
AGENT = str(uuid.uuid4())


class HookTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.inbox = Path(tmp.name) / "inbox"

    def invoke(self, payload):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        proc = subprocess.run(
            [sys.executable, "-I", "-S", str(HERE / "hook.py")],
            input=raw, env={**os.environ, "HOLOSTAR_INBOX": str(self.inbox)},
            capture_output=True, timeout=3, check=True,
        )
        self.assertEqual(proc.stdout, b"{}" + os.linesep.encode())
        self.assertEqual(proc.stderr, b"")

    def test_subagent_allowlist(self):
        start = time.time_ns() // 1_000_000
        self.invoke(dict(
            hook_event_name="SubagentStop", session_id=THREAD, turn_id=TURN, agent_id=AGENT,
            agent_type="engineer", tool_name="Bash", transcript_path="/SECRET",
            cwd="SECRET", prompt="SECRET", tool_input={"command": "SECRET"},
            tool_response="SECRET", last_assistant_message="SECRET", extra="SECRET",
        ))
        [file] = self.inbox.iterdir()
        if os.name == "posix":
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.inbox.stat().st_mode & 0o777, 0o700)
        content = file.read_text()
        self.assertNotIn("SECRET", content)
        event = json.loads(content)
        self.assertEqual(uuid.UUID(event["id"]).hex + ".json", file.name)
        self.assertGreaterEqual(event["at"], start)
        self.assertLessEqual(event["at"], time.time_ns() // 1_000_000)
        self.assertEqual(event, dict(
            id=file.stem, at=event["at"], event="SubagentStop", thread=THREAD,
            turn=TURN, agent=AGENT, role="engineer", tool="Bash",
        ))

    def test_unrecognized_fields(self):
        self.invoke(dict(hook_event_name="SessionStart", session_id=THREAD, agent_type="SECRET",
                         tool_name="mcp__SECRET", agent_id="../../SECRET", turn_id=["SECRET"]))
        [file] = self.inbox.iterdir()
        event = json.loads(file.read_text())
        self.assertTrue(all(event[key] == "" for key in ("agent", "turn", "role", "tool")))

    def test_malformed_and_oversized_input(self):
        for raw in (b"{", b"\xff", [], None, {"hook_event_name": "Stop", "session_id": "bad"},
                    {"session_id": THREAD, "hook_event_name": "invalid"},
                    {"session_id": THREAD, "hook_event_name": "Stop", "prompt": "X" * (8 << 20)}):
            self.invoke(raw)
        self.assertFalse(self.inbox.exists())

    def test_unavailable_inbox(self):
        self.inbox.write_text("untouched")
        self.invoke({"hook_event_name": "Stop", "session_id": THREAD})
        self.assertEqual(self.inbox.read_text(), "untouched")

    def test_all_configured_events_concurrent(self):
        hooks = json.loads((HERE / "hooks.example.json").read_text())["hooks"]
        self.assertEqual(set(hooks), {"SessionStart", "SessionEnd", "UserPromptSubmit",
                                     "SubagentStart", "SubagentStop", "Stop", "Interrupt"})
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.invoke, ({"session_id": THREAD, "hook_event_name": k} for k in hooks)))
        files = list(self.inbox.iterdir())
        self.assertEqual(len(files), len(hooks))
        self.assertEqual({json.loads(f.read_text())["event"] for f in files}, set(hooks))


if __name__ == "__main__":
    unittest.main()
