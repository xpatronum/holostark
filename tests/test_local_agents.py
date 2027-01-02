"""Exercise the CLI in isolated processes, with no board, voice providers or external APIs."""

import asyncio
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from holostark.agent import AgentRegistry, AgentState, IAgent, RunResult
from holostark.agents import AgentError, AgentSpec, LocalAgent, load_agent
from holostark.agents.catalog import discover
from holostark.agents.files import read_json
from holostark.agents.journal import HISTORY_LIMIT
from holostark.agents.scaffold import create

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX file locks and Unix sockets")
CLI = [sys.executable, "-B", "-m", "holostark.hub.cli"]


@pytest.fixture
def commands(tmp_path, monkeypatch):
    for key in ("RUN", "AGENT_ID", "HOLOSTARK_RUN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOLOSTARK_AGENTS_DIR", str(tmp_path / "agents"))
    monkeypatch.setenv("HOLOSTARK_SOCKET", str(tmp_path / "socket" / "api.sock"))

    def invoke(*args, expected=0):
        result = subprocess.run([*CLI, *args], check=False, capture_output=True, text=True, timeout=5)
        assert result.returncode == expected, result
        return result.stdout + result.stderr

    return invoke


def test_new_agent_is_a_native_worker_and_preserves_relative_imports(tmp_path, commands):
    assert "agent.py" in commands("new", "check-1", "--title", "Smoke test")
    spec = discover(tmp_path / "agents")["check-1"]
    assert spec.run == "demo"
    assert "Hello from check-1" in commands("run", "check-1")
    assert not (tmp_path / "socket").exists()
    entry = spec.directory / "agent.py"
    (spec.directory / "client.py").write_text("def read(): return '42 records'")
    entry.write_text(
        "from .client import read\n" + entry.read_text().replace('"Hello from " + self.spec.agent', "read()")
    )
    registry = AgentRegistry()
    registry.register("worker", load_agent(spec))
    host = registry.require("worker", IAgent)
    assert asyncio.run(host.run()) == RunResult.OK
    assert "42 records" in commands("status", "check-1")
    assert [row["state"] for row in spec.history()][:3] == ["done", "working", "working"]
    assert (spec.directory / ".history.json").stat().st_mode & 0o077 == 0
    commands("new", "check-1", "--title", "Other title", expected=2)
    assert "from .client" in entry.read_text()


def test_telegram_quickstart_reports_the_sample_result_without_a_workspace(tmp_path, commands):
    commands("new", "news", "--template", "telegram")
    result = commands("run", "news")
    assert result.splitlines()[-1] == "demo / news · done · Telegram mode=sample posts=2 matches=1"
    assert not (tmp_path / "socket").exists()


def test_catalog_is_data_only_even_for_paused_workers(tmp_path, commands):
    commands("new", "other")
    folder = tmp_path / "agents/other"
    (folder / "agent.py").write_text(
        "from pathlib import Path\nPath(__file__).with_name('imported').touch()\nraise RuntimeError('private')"
    )
    assert "other" in commands("list")
    assert "paused" in commands("pause", "other")
    assert "paused" in commands("run", "other", expected=2)
    assert "paused" in commands("status", "other")
    assert "enabled" in commands("resume", "other")
    assert not (folder / "imported").exists()
    assert "private" not in commands("run", "other", expected=2)
    assert (folder / "imported").exists()


def test_same_agent_id_in_two_projects_keeps_separate_clients(tmp_path):
    for label in ("first", "second"):
        spec = create(tmp_path / label, "news", "demo", "News", "basic")
        (spec.directory / "client.py").write_text(f"VALUE = {label!r}")
        entry = spec.directory / "agent.py"
        entry.write_text(
            "from .client import VALUE\n"
            + entry.read_text().replace('"Hello from " + self.spec.agent', "VALUE")
        )
        assert load_agent(spec).run() == RunResult.OK
        assert spec.history()[0]["note"] == label


def test_foreground_loop_checks_pause_before_each_pass(tmp_path, monkeypatch):
    from holostark.agents import cli as local

    spec = create(tmp_path, "poll", "run", "Poll", "basic")
    ticks = []

    def interval(seconds):
        assert seconds == 30
        ticks.append(len(spec.history()))
        if len(ticks) == 1:
            spec.pause()
        elif len(ticks) == 2:
            spec.resume()
        else:
            raise KeyboardInterrupt

    monkeypatch.setattr(local.time, "sleep", interval)
    assert local.run(spec, None, 30) == 130
    assert ticks == [3, 3, 6]


def test_exclusive_pass_can_drain_while_paused_across_processes(tmp_path, commands):
    commands("new", "busy")
    folder = tmp_path / "agents/busy"
    (folder / "agent.py").write_text(
        """from holostark.agents import LocalAgent
import time

class Agent(LocalAgent):
    def check(self):
        with (self.directory / "runs").open("a") as out:
            out.write("x")
        while not (self.directory / "release").exists():
            time.sleep(.02)
        return "finished"
"""
    )
    process = subprocess.Popen([*CLI, "run", "busy"], stdout=subprocess.PIPE, text=True)
    try:
        for _ in range(150):
            if (folder / "runs").exists():
                break
            time.sleep(0.02)
        assert "running" in commands("run", "busy", expected=2)
        assert "stopping" in commands("pause", "busy")
        assert "stopping" in commands("status", "busy")
    finally:
        (folder / "release").touch()
        output, _ = process.communicate(timeout=4)
    assert process.returncode == 0 and "finished" in output
    assert "paused" in commands("run", "busy", expected=2)
    assert "enabled" in commands("resume", "busy")
    assert (folder / "runs").read_text() == "x"
    assert "finished" in commands("run", "busy")
    assert (folder / "runs").read_text() == "xx"


def test_workspace_is_opt_in_and_queued_during_an_outage(tmp_path, commands):
    commands("new", "demo", "--run", "release")
    commands("run", "demo")
    assert not (tmp_path / "socket").exists()
    commands("run", "demo", "--publish")
    updates = [read_json(p) for p in sorted((tmp_path / "socket/events").glob("*.json"))]
    assert [e["state"] for e in updates] == ["working", "working", "done"]
    assert len({e["delivery_id"] for e in updates}) == 3
    assert all(e["agent"] == "demo" and e["run"] == "release" for e in updates)


@pytest.mark.parametrize("value", ["", ".", "..", ".hide", "agent/name", "a b", "a" * 81])
def test_identifiers_are_never_paths(tmp_path, value):
    with pytest.raises(ValueError):
        create(tmp_path, value, "demo", "Example", "basic")
    with pytest.raises(ValueError):
        AgentSpec.load(tmp_path, value)
    assert not list(tmp_path.iterdir())


def test_untrusted_files_and_changed_binding_are_rejected(tmp_path, commands, monkeypatch):
    commands("new", "check")
    root = tmp_path / "agents"
    spec = AgentSpec.load(root, "check")
    monkeypatch.setenv("RUN", "different")
    assert "identity changed" in commands("run", "check", expected=2)
    assert spec.history() == []
    (root / "alias").symlink_to(spec.directory, target_is_directory=True)
    with pytest.raises(ValueError):
        AgentSpec.load(root, "alias")
    (spec.directory / "agent.py").unlink()
    (spec.directory / "agent.py").symlink_to(__file__)
    with pytest.raises(ValueError):
        load_agent(spec)
    (spec.directory / "agent.json").write_text('{"run": "demo", "title": "hi", "command": ["whoami"]}')
    with pytest.raises(ValueError):
        AgentSpec.load(root, "check")


def test_class_command_rechecks_manifest_before_import(tmp_path, commands):
    spec = create(tmp_path / "agents", "one", "run", "Original", "basic")
    spec.manifest.write_text(json.dumps({"run": spec.run, "title": "Changed"}))
    result = commands("run", "one", "--expect-revision", spec.revision, expected=2)
    assert "manifest changed" in result
    assert not spec.state_file("history.json").exists()


@pytest.mark.parametrize("exit_value", ["0", "'sensitive detail'"])
def test_class_import_exit_neither_succeeds_nor_leaks(tmp_path, commands, exit_value):
    spec = create(tmp_path / "agents", "one", "run", "One", "basic")
    (spec.directory / "agent.py").write_text(f"raise SystemExit({exit_value})")
    result = commands("run", "one", expected=2)
    assert "SystemExit" in result and "sensitive detail" not in result


def test_progress_outside_a_pass_cannot_replace_or_republish_its_result(tmp_path):
    spec = create(tmp_path, "one", "run", "Check", "basic")
    events = []
    worker = load_agent(spec, events.append)
    assert worker.run() == RunResult.OK
    before = spec.journal()
    published = list(events)
    for sender in (worker, load_agent(spec, events.append)):
        with pytest.raises(ValueError, match="no longer owns"):
            sender.progress("Late result")
    assert spec.journal() == before
    assert events == published
    assert events[-1]["state"] == "done"


def test_in_flight_progress_cannot_overtake_the_final_report(tmp_path, monkeypatch):
    from holostark.agents import journal

    writing, finished = Event(), Event()
    save = journal.write_json
    states = []

    def delayed_write(path, data):
        if data["events"][0]["note"] == "Partial":
            writing.set()
            finished.wait(timeout=0.2)
        save(path, data)

    def publish(event):
        states.append(event["state"])
        if event["state"] == "done":
            finished.set()

    class Concurrent(LocalAgent):
        def check(self):
            self.pending = pool.submit(self.progress, "Partial")
            assert writing.wait(timeout=3)
            return "Complete"

    monkeypatch.setattr(journal, "write_json", delayed_write)
    spec = create(tmp_path, "poll", "run", "Poll", "basic")
    worker = Concurrent(spec, publish)
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert worker.run() == RunResult.OK
        worker.pending.result()
    assert states == ["working", "working", "done"]
    events, runs = spec.journal()
    assert events[0]["state"] == runs[0]["state"] == "done"


def test_new_execution_keeps_older_event_only_history(tmp_path):
    spec = create(tmp_path, "poll", "run", "Poll", "basic")
    old = {"state": "done", "note": "Recorded before upgrade", "ts": 1}
    spec.state_file("history.json").write_text(json.dumps({"agent": "poll", "run": "run", "events": [old]}))
    assert load_agent(spec).run() == RunResult.OK
    events, runs = spec.journal()
    assert events[-1] == old
    assert len(runs) == 1 and runs[0]["state"] == "done"


@pytest.mark.parametrize("change", [{"updated_ms": 0}, {"note": "x" * 501}, {"private": "do not log"}])
def test_malformed_run_is_not_published_or_overwritten(tmp_path, change):
    spec = create(tmp_path, "poll", "run", "Poll", "basic")
    assert load_agent(spec).run() == RunResult.OK
    path = spec.state_file("history.json")
    data = read_json(path)
    data["runs"][0].update(change)
    path.write_text(json.dumps(data))
    updates = []
    with pytest.raises(ValueError, match="^Invalid agent history$"):
        load_agent(spec, updates.append).run()
    assert updates == [] and read_json(path) == data


def test_failed_pass_does_not_publish_exception_data_and_history_is_bounded(tmp_path):
    spec = create(tmp_path, "one", "run", "Check", "basic")
    events = []

    class Broken(LocalAgent):
        def check(self):
            self.progress("Ready")
            raise RuntimeError("credential-from-provider")

    worker = Broken(spec, events.append)
    assert worker.pause() == AgentState.PAUSED
    assert worker.run() == RunResult.BUSY and not events
    assert worker.resume() == AgentState.ENABLED
    for _ in range(HISTORY_LIMIT):
        assert worker.run() == RunResult.FAILED
    assert events[-1]["state"] == "blocked"
    assert "credential-from-provider" not in json.dumps(events) + str(spec.history())
    assert len(spec.history()) == HISTORY_LIMIT
    assert AgentSpec(spec.directory, "other", "Other").history() == []
    assert worker.status() == AgentState.ENABLED


@pytest.mark.parametrize("note", ["", " " * 3, 5, "x" * 501, AgentError("Configure the source")])
def test_actionable_errors_and_invalid_results_are_blocked(tmp_path, note):
    class Sample(LocalAgent):
        def check(self):
            if isinstance(note, Exception):
                raise note
            return note

    spec = create(tmp_path, "test", "run", "Example", "basic")
    assert Sample(spec).run() == RunResult.FAILED
    assert spec.history()[0]["state"] == "blocked"
    if isinstance(note, AgentError):
        assert spec.history()[0]["note"] == str(note)


def test_cli_resolves_a_trusted_root_alias_before_binding_agents(tmp_path, commands):
    root = tmp_path / "trusted"
    root.mkdir()
    (tmp_path / "agents").symlink_to(root, target_is_directory=True)
    commands("new", "digest")
    assert "digest\tdemo\tenabled" in commands("list")
    assert "Hello from digest" in commands("run", "digest")
    assert "paused" in commands("pause", "digest")
    assert "enabled" in commands("resume", "digest")
    assert (root / "digest" / ".history.json").is_file()
