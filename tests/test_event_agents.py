"""Public event SDK, CLI routing and callback lifetime. All transports are in memory."""

import asyncio
import signal
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from holostark.agents import (
    AgentMessage,
    AgentSpec,
    AgentState,
    AgentTask,
    IEventSource,
    RunResult,
    ScheduleTick,
    load_agent,
    serve_agent,
)
from holostark.agents.manifest import Triggers
from holostark.agents.scaffold import create
from holostark.agents.subscription import WorkspaceEvents
from holostark.board import HoloStarClient
from holostark.controls import LocalControl
from holostark.errors import Conflict, ProviderError
from holostark.launcher import cli


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOLOSTARK_SOCKET", str(tmp_path / "hub.sock"))
    for name in ("RUN", "AGENT_ID", "HOLOSTARK_AGENTS_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(signal, "signal", Mock())


def manifest(triggers, code="raise AssertionError"):
    path = Path("analyst.yaml")
    path.write_text(f"run: demo\nentrypoint: ./worker.py:Analyst\ntriggers: {triggers}\n")
    Path("worker.py").write_text(code)
    return path


def message(**fields):
    data = dict(id="first", ts=1, agent="analyst", run="demo", author="editor", text="private message")
    return AgentMessage(**(data | fields))


class Source(IEventSource):
    def __init__(self, *items):
        self.items = iter(items)
        self.committed = []

    async def receive(self):
        return next(self.items, None)

    async def acknowledge(self, event):
        self.committed.append(event)


def test_primary_cli_discovers_yaml_and_legacy_alias_is_compatible(capsys, monkeypatch):
    from holostark.hub.cli import main as legacy

    monkeypatch.setattr(cli, "detect_host", Mock(side_effect=AssertionError))
    assert cli.main(["agent", "new", "analyst", "--template", "events"]) == 0
    assert "Next: holostark serve-agent analyst" in capsys.readouterr().out
    Path("agents/analyst.py").write_text('raise RuntimeError("private failure")')
    assert cli.main(["agent", "inspect", "analyst"]) == 0
    assert "on_message(ctx, message)" in capsys.readouterr().out
    assert legacy(["pause", "analyst"]) == 0
    assert cli.main(["serve-agent", "analyst"]) == RunResult.BUSY
    assert cli.main(["agent", "serve", "--config", "agents/analyst.yaml"]) == RunResult.BUSY
    assert legacy(["serve", "analyst", "--directory", "agents"]) == RunResult.BUSY
    monkeypatch.setenv("HOLOSTARK_AGENTS_DIR", "agents")
    assert cli.main(["agent", "resume", "analyst"]) == 0
    for args in (
        ["agent", "run", "analyst"],
        ["serve-agent", "analyst", "--every", "15"],
        ["serve-agent", "analyst", "--config", "agents/analyst.yaml"],
        ["serve-agent", "analyst", "--expect-revision", "wrong"],
        ["serve-agent", "../analyst"],
    ):
        with pytest.raises(SystemExit) as exc:
            cli.main(args)
        assert exc.value.code == 2
    assert "private failure" not in str(capsys.readouterr())


def test_workspace_alias_does_not_launch_console(monkeypatch):
    from holostark.hub import __main__

    run = Mock()
    monkeypatch.setattr(__main__, "run", run)
    monkeypatch.setattr(cli, "detect_host", Mock(side_effect=AssertionError))
    assert cli.main(["workspace"]) == 0
    run.assert_called_once_with()


@pytest.mark.parametrize(
    "bad",
    [
        "{}",
        "null",
        "{messages: false}",
        "{tasks: 1}",
        "{schedule: 0s}",
        "{schedule: 24}",
        "{schedule: -2m}",
        "{schedule: 1ms}",
        "{messages: true, extra: secret}",
    ],
)
def test_bad_triggers_fail_closed(bad):
    with pytest.raises(ValueError, match="triggers") as caught:
        AgentSpec.from_file(manifest(bad))
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize(
    "method",
    [
        "pass",
        "def on_message(self, ctx, msg): pass",
        "async def on_message(self, ctx): pass",
    ],
)
def test_bad_callback_fails_before_subscribing(method):
    path = manifest(
        "{messages: true}", f"from holostark.agents import Agent\nclass Analyst(Agent):\n    {method}\n"
    )
    with pytest.raises(ValueError, match="async on_message"):
        serve_agent(path, sources=[Source()])


def test_duplicate_listener_and_manual_pass_are_prevented(tmp_path):
    spec = create(tmp_path / "one", "analyst", "demo", "analyst", "events")
    other = create(tmp_path / "two", "analyst", "demo", "analyst", "events")
    with pytest.raises(ValueError, match="serve-agent"):
        load_agent(spec)
    with spec.listen(tmp_path / "hub.sock") as acquired:
        assert acquired and spec.status() == AgentState.LISTENING
        assert serve_agent(spec, sources=[Source()]) == RunResult.BUSY
        with pytest.raises(ValueError, match="already has a listener"):
            serve_agent(other)
        with spec.claim() as active:
            assert active and spec.pause() == AgentState.STOPPING
        assert spec.status() == AgentState.PAUSED
        assert spec.resume() == AgentState.LISTENING
    assert spec.status() == AgentState.ENABLED


def test_one_instance_fresh_context_and_no_ack_after_failure():
    path = manifest(
        "{messages: true}",
        """\
from holostark.agents import Agent
import asyncio

class Analyst(Agent):
    last = None

    async def on_message(self, ctx, message):
        if self.last:
            assert ctx is not self.last and self.loop is asyncio.get_running_loop()
            try:
                self.last.progress("stale")
            except ValueError:
                raise RuntimeError(message.text)
            raise AssertionError
        self.last = ctx
        self.loop = asyncio.get_running_loop()
        return "First event"
""",
    )
    source = Source(message(), message(id="second"), message(id="third"))
    reports = []
    assert serve_agent(path, reports.append, sources=[source]) == RunResult.FAILED
    assert source.committed == [message()]
    assert reports[-1]["state"] == "blocked" and "RuntimeError" in reports[-1]["note"]
    assert "private message" not in str(reports) + Path(".analyst.history.json").read_text()


@pytest.mark.parametrize(
    "fields", [{"run": "other"}, {"agent": "someone"}, {"agent": ""}, {"author": "analyst"}]
)
def test_misrouted_events_never_reach_a_handler_or_ack(tmp_path, fields):
    spec = create(tmp_path, "analyst", "demo", "analyst", "events")
    source = Source(message(**fields))
    assert serve_agent(spec, sources=[source]) == RunResult.FAILED
    assert source.committed == []


def test_ack_delay_does_not_block_independent_source():
    path = manifest(
        "{messages: true, schedule: 30m}",
        """\
from holostark.agents import Agent

class Analyst(Agent):
    async def on_message(self, ctx, message):
        return "Handled"

    async def on_schedule(self, ctx):
        return "Tick"
""",
    )
    started, tick = asyncio.Event(), asyncio.Event()

    class SlowReceipt(Source):
        async def acknowledge(self, event):
            started.set()
            await asyncio.wait_for(tick.wait(), timeout=1)
            await super().acknowledge(event)

    class Timer(Source):
        async def receive(self):
            await started.wait()
            return await super().receive()

        async def acknowledge(self, event):
            tick.set()

    inbox = SlowReceipt(message())
    assert serve_agent(path, sources=[inbox, Timer(ScheduleTick())]) == RunResult.OK
    assert inbox.committed == [message()]
    assert AgentSpec.from_file(path).history()[0]["note"] == "Tick"
    assert Triggers(schedule="30m").seconds == 1800


@pytest.mark.parametrize("failure", [Conflict("race"), ProviderError("disconnected")])
def test_guarded_claim_retries_one_lost_receipt_but_skips_conflicts(tmp_path, failure):
    spec = create(tmp_path, "analyst", "demo", "analyst", "events")
    task = AgentTask(
        id="item",
        run="demo",
        agent="analyst",
        owner=None,
        state="queued",
        title="one two",
        body="",
        created_by="editor",
        result="",
        ts=3,
    )
    owned = dict(task.model_dump(), state="working", owner="analyst", ts=4)
    request = AsyncMock(side_effect=[failure, owned, dict(owned, state="done", result="Counted 2 words")])
    source = Source(task)
    assert serve_agent(spec, sources=[source], workspace=Mock(request_json=request)) == RunResult.OK
    calls = request.await_args_list
    if isinstance(failure, Conflict):
        assert len(calls) == 1
        assert spec.history()[0]["note"] == "Assignment changed"
    else:
        assert calls[0] == calls[1]
        assert calls[0].args[1]["expected_ts"] == 3 and calls[0].args[1]["claim_id"]
        assert calls[2].args[0] == "tasks/item/done"
        assert spec.history()[0]["note"] == "Counted 2 words"


def test_reconnect_read_and_ack_with_no_redelivery(tmp_path, monkeypatch):
    spec = create(tmp_path, "analyst", "demo", "analyst", "events")
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    responses = iter(
        [
            httpx.Response(503),
            httpx.Response(200, text=": disconnected\n\n"),
            httpx.Response(200, text='data: {"message":' + message().model_dump_json() + "}\n\n"),
            httpx.Response(503),
            httpx.Response(200, json={"id": "first", "run": "demo", "agent": "analyst"}),
        ]
    )
    sent = []

    def respond(request):
        sent.append(request.method)
        return next(responses)

    client = HoloStarClient(0, transport=httpx.MockTransport(respond))
    source = WorkspaceEvents(spec, Triggers(messages=True), client)
    assert asyncio.run(source.receive()) == message()
    asyncio.run(source.acknowledge(message()))
    assert sent == ["GET", "GET", "GET", "POST", "POST"]


def test_incompatible_hub_cannot_get_a_phantom_registration(tmp_path):
    spec = create(tmp_path, "analyst", "demo", "analyst", "events")
    client = HoloStarClient(
        0, transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"ready": True}))
    )
    publish = Mock()
    with pytest.raises(ValueError, match="Restart"):
        serve_agent(spec, publish, workspace=client)
    publish.assert_not_called()


def test_controls_only_start_workspace_agent_on_configured_socket(tmp_path):
    spec = create(tmp_path, "analyst", "demo", "analyst", "events")
    local = LocalControl(spec, socket=None)
    assert asyncio.run(local.status())["state"] == "unavailable"
    assert local.actions("unavailable") == []
    remote = LocalControl(spec, socket=str(tmp_path / "hub.sock"))
    assert "serve" in remote.process.config.command
    assert "--publish" in remote.process.config.command
    assert remote.actions("listening") == ["pause"]
    assert remote.actions("paused") == ["resume"]


def test_board_starts_and_stops_its_own_timer_without_a_workspace(tmp_path):
    path = manifest(
        "{schedule: 1s}",
        """\
from holostark.agents import Agent

class Analyst(Agent):
    async def on_schedule(self, ctx):
        return "Timer fired"
""",
    )
    spec = AgentSpec.from_file(path)
    control = LocalControl(spec, socket=None)

    async def exercise():
        await control.apply("start")
        try:
            async with asyncio.timeout(6):
                while not spec.history() or spec.history()[0]["state"] != "done":
                    await asyncio.sleep(0.05)
            assert spec.history()[0]["note"] == "Timer fired"
            assert (await control.status())["state"] == "listening"
            await control.apply("pause")
            assert control.actions((await control.status())["state"]) == ["resume", "stop"]
            await control.apply("stop")
            assert (await control.status())["state"] == "paused"
            await control.apply("resume")
            assert (await control.status())["state"] == "enabled"
        finally:
            await control.close()

    asyncio.run(exercise())
    assert not (tmp_path / "events").exists()


def test_changefeed_wakes_only_addressed_waiters_and_cleans_up():
    from holostark.hub.storing.inbox import PENDING, Inbox

    inbox = Inbox()
    with (
        inbox.subscribe("demo", "analyst", ("posts",)) as comments,
        inbox.subscribe("demo", "analyst", ("tasks",)) as tasks,
        inbox.subscribe("demo", "editor", ("posts",)) as editor,
    ):
        row = dict(run="demo", agent="analyst")
        inbox.notify("posts", {**row, PENDING: False})
        inbox.notify("posts", {**row, PENDING: True, "run": "elsewhere"})
        inbox.notify("tasks", {**row, "state": "working"})
        assert not any(item.is_set() for item in (comments, tasks, editor))
        inbox.notify("posts", {**row, PENDING: True})
        assert comments.is_set() and not tasks.is_set() and not editor.is_set()
        inbox.notify("tasks", {**row, "state": "queued"})
        assert tasks.is_set() and not editor.is_set()
        inbox.disconnect()
        assert editor.is_set()
    assert not inbox._waiters
