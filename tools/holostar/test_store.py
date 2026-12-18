"""Offline tests for history transitions, hook identity and inbox delivery."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, sentinel
import uuid

from tools.holostar import store


ROOT = str(uuid.UUID(int=1))
CHILD = str(uuid.UUID(int=2))
TURN = str(uuid.UUID(int=3))
EVENT = uuid.UUID(int=4).hex


def frame(state="running", turn=TURN):
    child = dict(id=CHILD, turn=turn, state=state, role="engineer", project="demo",
                 start=500, end=1300 if state == "completed" else None, last=1500,
                 task="SECRET")
    root = dict(id=ROOT, turn="", state="unknown", role="main", project="demo")
    return {"main": [root], "runs": [child]}


def record(**changes):
    return dict(id=EVENT, at=900, event="SubagentStart", thread=ROOT,
                agent=CHILD, role="default", turn=TURN, tool="") | changes


class EventTest(unittest.TestCase):
    def test_completed_between_polls_and_replay(self):
        complete = frame("completed")
        events = list(store.transitions({}, complete))
        self.assertEqual([(e["event"], e["at"]) for e in events],
                         [("started", 500), ("completed", 1300)])
        self.assertEqual(len({e["id"] for e in events}), 2)
        self.assertNotIn("SECRET", json.dumps(events))
        self.assertEqual(list(store.transitions({}, complete)), events)
        self.assertEqual(list(store.transitions(complete, complete)), [])
        self.assertEqual(list(store.transitions(frame(), complete)), events[1:])

    def test_followup_turn_and_terminal_fallback(self):
        previous = frame("completed")
        following = frame(turn=str(uuid.UUID(int=5)))
        [start] = store.transitions(previous, following)
        self.assertEqual(start["event"], "started")
        self.assertNotEqual(start["id"], next(store.transitions({}, previous))["id"])
        for state in ("interrupted", "failed"):
            [terminal] = store.transitions(frame(), frame(state))
            self.assertEqual((terminal["event"], terminal["at"]), (state, 1500))
        self.assertEqual(list(store.transitions(frame(), frame("quiet"))), [])

    def test_subagent_identity_uses_child_and_parent(self):
        lookup = store.by_thread(frame())
        raw = record(prompt="SECRET", tool="SECRET", cwd="SECRET", transcript_path="SECRET")
        event = store.hook_event(raw, lookup)
        self.assertEqual(event, dict(id=EVENT, source="hook", event="SubagentStart", at=900,
                                     thread=CHILD, turn=TURN, parent=ROOT,
                                     role="engineer", project="demo"))
        self.assertEqual(store.hook_event(raw, lookup), event)
        del lookup[CHILD]
        early = store.hook_event(record(role="SECRET"), lookup)
        self.assertEqual(early["project"], "demo")
        self.assertEqual(early["role"], "")

    def test_session_event_and_invalid_input(self):
        lookup = store.by_thread(frame())
        event = store.hook_event(record(event="Stop", agent=""), lookup)
        self.assertEqual((event["thread"], event["parent"], event["role"]), (ROOT, "", "main"))
        for field in ({"thread": "/SECRET"}, {"at": True}, {"at": -1},
                      {"id": "../SECRET"}, {"event": "SECRET"}):
            with self.subTest(field=field), self.assertRaises(ValueError):
                store.hook_event(record(**field), lookup)


class InboxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.inbox = Path(tmp.name)
        self.path = self.inbox / (EVENT + ".json")
        self.path.write_text(json.dumps(record()))

    def drain(self, current):
        store.drain(sentinel.connection, current, self.inbox)

    @patch.object(store, "save")
    def test_write_failure_keeps_file_and_retry_is_idempotent(self, save):
        save.side_effect = RuntimeError("offline")
        with self.assertRaises(RuntimeError):
            self.drain(frame())
        self.assertEqual(json.loads(self.path.read_text()), record())
        first = save.call_args
        save.side_effect = None
        self.drain(frame())
        self.assertFalse(self.path.exists())
        self.drain(frame())
        self.assertEqual(save.call_args_list, [first, first])
        self.assertEqual(first.args[:2], (sentinel.connection, "events"))
        self.assertEqual(first.args[2]["id"], EVENT)

    @patch.object(store, "save")
    def test_quarantine_mismatched_event_id(self, save):
        self.path.write_text(json.dumps(record(id=uuid.UUID(int=99).hex)))
        self.drain(frame())
        save.assert_not_called()
        self.assertFalse(self.path.exists())
        self.assertTrue(self.path.with_suffix(".invalid").exists())

    @patch.object(store, "save")
    def test_quarantine_untrusted_voice_stage(self, save):
        self.path.write_text(json.dumps(record(source="voice", thread=uuid.uuid4().hex,
                                              event="tool_started:SECRET")))
        self.drain(frame() | {"default": "demo"})
        save.assert_not_called()
        self.assertTrue(self.path.with_suffix(".invalid").exists())

    @patch.object(store, "save")
    def test_wait_for_session_metadata(self, save):
        with patch.object(store.time, "time", return_value=1):
            self.drain({"main": [], "runs": []})
            save.assert_not_called()
            self.assertTrue(self.path.exists())
            self.drain(frame())
            self.assertEqual(save.call_args.args[2]["project"], "demo")
            self.assertFalse(self.path.exists())

    @patch.object(store, "save")
    def test_windows_hooks_do_not_require_linux_threads(self, save):
        with patch.object(store.time, "time", return_value=1):
            store.drain(sentinel.connection, {"main": [], "runs": []}, self.inbox, windows=True)
        event = save.call_args.args[2]
        self.assertEqual((event["project"], event["thread"], event["role"]),
                         ("windows", CHILD, "default"))
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
