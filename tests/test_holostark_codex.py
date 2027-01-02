"""Private stdio tests. No CLI login, network, GPU, or installed model required."""

import asyncio
import os
from contextlib import aclosing
import sys

import pytest

from holostark.harness.codex import CodexHarness
from holostark.harness.mask import ScreenReport, VoiceCue
from holostark.harness.mask import AgentRequest, ApprovalRequired, TextDelta, ToolCompleted, ToolStarted, TurnCompleted
from holostark.board import Workspace
from holostark.errors import ProviderError


MESSAGES = [{"role": "system", "content": "Кратко."}, {"role": "user", "content": "Вопрос?"}]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def cli(tmp_path, monkeypatch):
    monkeypatch.delenv("HOLOSTARK_CODEX_EFFORT", raising=False)
    wrapper = tmp_path / "fake-codex"
    monkeypatch.setenv("HOLOSTARK_CODEX_BIN", str(wrapper))
    monkeypatch.setenv("HOLOSTARK_CODEX_MODEL", "test-model")
    wrapper.write_text(r'''
import json, os, sys, time

def read(method):
    msg = json.loads(input())
    assert msg["method"] == method
    return msg.get("params")

def send(**event):
    print(json.dumps(event), flush=True)

def notify(method, **params):
    send(method=method, params={"threadId": "t1", **params})

assert sys.argv[1:4] == ["app-server", "--listen", "stdio://"]
for f in ["shell_tool", "plugins", "apps", "hooks", "multi_agent"]:
    assert sys.argv[sys.argv.index(f)-1] == "--disable"
assert "Вопрос?" not in str(sys.argv)
initialize = read("initialize")
send(id=1, result={})
read("initialized")
read("config/read")
send(id=2, result={"config": {"mcp_servers": {"foreign": {"command": "stop"}}}})
cfg = read("thread/start")
assert os.path.samefile(cfg["cwd"], os.getcwd()) and not os.listdir()
assert cfg["ephemeral"] and cfg["sandbox"] == "read-only" and cfg["approvalPolicy"] == "never"
assert cfg["model"] == "test-model"
assert cfg["config"]["mcp_servers"]["foreign"]["enabled"] is False
assert "Кратко." in cfg["developerInstructions"] and "Вопрос?" not in cfg["developerInstructions"]
mode = os.getenv("FAKE_MODE")
if mode == "yaml":
    assert "Ответь вслух" not in cfg["developerInstructions"]
if mode in ("voice", "tools"):
    assert "VOICE: " in cfg["developerInstructions"] and "ирони" in cfg["developerInstructions"]
else:
    assert "VOICE: " not in cfg["developerInstructions"]
web = "live" if mode == "tools" else "disabled"
assert cfg["config"]["web_search"] == web and 'web_search="'+web+'"' in sys.argv
if mode == "python":
    assert initialize["capabilities"]["experimentalApi"]
    assert [tool["name"] for tool in cfg["dynamicTools"]] == ["read_board", "run_python"]
elif mode in ("tools", "foreign", "write", "outage", "malformed"):
    assert initialize["capabilities"]["experimentalApi"]
    assert [tool["name"] for tool in cfg["dynamicTools"]] == ["read_board"]
else:
    assert "dynamicTools" not in cfg
send(id=3, result={"thread": {"id": "t1"}, "approvalPolicy": "never",
                   "sandbox": {"type": "readOnly", "networkAccess": mode == "unsafe"}})
turn = read("turn/start")
assert turn["effort"] == ("medium" if mode == "fallback" else "low")
assert json.loads(turn["input"][0]["text"]) == [{"role": "user", "content": "Вопрос?"}]
if mode == "approval":
    send(id=77, method="item/commandExecution/requestApproval", params={"secret": "xyz"})
elif mode == "error":
    send(id=4, error={"message": "secret xyz"})
elif mode == "hang":
    time.sleep(20)
elif mode == "invalid":
    print("secret xyz", flush=True)
else:
    send(id=4, result={"turn": {"id": "u1"}})
    if mode == "python":
        for index, args in enumerate([{"code":"print(25)","url":"https://other.invalid"},
                                      {"code":"print(25)","source":"test"}]):
            send(id=10+index, method="item/tool/call", params={"threadId":"t1",
                 "tool":"run_python", "arguments":args})
            response = json.loads(input())
            assert response["id"] == 10+index and response["result"]["success"] == bool(index)
            if index:
                assert "25" in response["result"]["contentItems"][0]["text"]
                assert "private chart" not in str(response)
    if mode == "tools":
        for phase in ("started", "completed"):
            notify("item/"+phase, item={"type":"webSearch", "query":"private-query"})
    if mode in ("tools", "foreign", "write", "outage", "malformed", "unconfigured"):
        args = {"view": "overview"}
        if mode == "malformed":
            args["url"] = "https://example.com"
        send(id=991, method="item/tool/call", params={"threadId":"other" if mode=="foreign" else "t1",
            "tool":"write_board" if mode=="write" else "read_board", "arguments":args})
        reply = json.loads(input())
        assert reply["id"] == 991 and reply["result"]["success"] == (mode == "tools")
        assert "private" not in str(reply)
        if mode == "tools":
            assert json.loads(reply["result"]["contentItems"][0]["text"])["projects"] == 0
            send(id=992, method="item/tool/call", params={"threadId":"t1", "tool":"read_board",
                 "arguments":{"view":"agents"}})
            assert json.loads(input())["result"]["success"]
    # Some app-server events carry the phase only on completion or only on start.
    notify("item/started", item={"id": "early", "type": "agentMessage"})
    notify("item/agentMessage/delta", itemId="early", delta="unclassified")
    notify("item/completed", item={"id":"early", "type":"agentMessage", "phase":"commentary", "text":"status"})
    notify("item/started", item={"id": "a", "type": "agentMessage", "phase": "commentary"})
    notify("item/agentMessage/delta", itemId="a", delta="commentary")
    notify("item/reasoning/textDelta", itemId="r", delta="reasoning")
    notify("item/completed", item={"type":"agentMessage", "id":"a", "text":"tool data"})
    for i, text in enumerate(["VOICE: Перепись обязательств.", "VOICE: Дубль."]):
        notify("item/completed", item={"type":"agentMessage", "id":str(i), "phase":"commentary", "text":text})
    notify("item/completed", item={"type": "commandExecution", "text": "tool data"})
    notify("item/started", item={"id": "b", "type": "agentMessage", "phase": "final_answer"})
    notify("item/agentMessage/delta", threadId="other", itemId="b", delta="unrelated")
    if mode != "fallback":
        notify("item/agentMessage/delta", itemId="b", delta="Привет")
        if mode == "pause":
            time.sleep(20)
        notify("item/agentMessage/delta", itemId="b", delta="!")
    notify("item/completed", item={"id":"b", "type": "agentMessage", "text":"Привет!"})
    notify("turn/completed", turn={"status": "completed"})
''', encoding="utf-8")
    # Windows has no shebang support and POSIX shebangs split paths at spaces.
    # Launch a real stdio child through this interpreter on every platform.
    children = []
    spawn = asyncio.create_subprocess_exec

    async def launch(binary, *args, **kwargs):
        assert binary == str(wrapper)
        child = await spawn(sys.executable, "-X", "utf8", binary, *args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    return children


def assert_reaped(children):
    assert len(children) == 1
    assert children[0].returncode is not None


@pytest.mark.anyio
@pytest.mark.parametrize("mode, expected", [("normal", ["Привет", "!"]), ("fallback", ["Привет!"])])
async def test_stream(cli, monkeypatch, mode, expected):
    monkeypatch.setenv("FAKE_MODE", mode)
    if mode == "fallback":
        monkeypatch.setenv("HOLOSTARK_CODEX_EFFORT", "medium")
    events = [event async for event in CodexHarness().stream(AgentRequest(MESSAGES))]
    assert isinstance(events[-1], TurnCompleted)
    assert events[:-1] == [TextDelta(text) for text in expected]
    assert_reaped(cli)


@pytest.mark.anyio
async def test_voice_cue_is_one_distinct_event_on_the_same_turn(cli, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "voice")
    request = AgentRequest(MESSAGES, cue_prompt="Добавь иронии.")
    events = [event async for event in CodexHarness().stream(request)]
    assert events[:-1] == [VoiceCue("Перепись обязательств."), TextDelta("Привет"), TextDelta("!")]
    assert isinstance(events[-1], TurnCompleted)
    assert_reaped(cli)


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["invalid", "error", "unsafe", "hang"])
async def test_fail_closed(cli, monkeypatch, mode):
    monkeypatch.setenv("FAKE_MODE", mode)
    with pytest.raises(ProviderError) as error:
        await anext(CodexHarness(timeout=1).stream(AgentRequest(MESSAGES)))
    assert "xyz" not in str(error.value)
    assert_reaped(cli)


@pytest.mark.anyio
async def test_approval_stops_child_before_emitting_metadata(cli, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "approval")
    async with aclosing(CodexHarness().stream(AgentRequest(MESSAGES))) as stream:
        assert isinstance(await anext(stream), ApprovalRequired)
        assert_reaped(cli)
        with pytest.raises(ProviderError) as error:
            await anext(stream)
        assert "xyz" not in str(error.value)


@pytest.mark.anyio
@pytest.mark.parametrize("cancel", [True, False])
async def test_first_delta_before_completion_and_shutdown(cli, monkeypatch, cancel):
    monkeypatch.setenv("FAKE_MODE", "pause")
    async with aclosing(CodexHarness().stream(AgentRequest(MESSAGES))) as stream:
        assert await asyncio.wait_for(anext(stream), 2) == TextDelta("Привет")
        if cancel:
            task = asyncio.create_task(anext(stream))
            await asyncio.sleep(.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    assert_reaped(cli)


class Board:
    reads = 0

    def __init__(self, offline=False):
        self.offline = offline

    async def snapshot(self):
        self.reads += 1
        if self.offline:
            raise ProviderError("private error")
        return Workspace(projects=[], cards=[], tasks=[])


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["tools", "malformed", "outage"])
async def test_search_and_read_only_board_events(cli, monkeypatch, mode):
    monkeypatch.setenv("FAKE_MODE", mode)
    board = Board(offline=mode == "outage")
    harness = CodexHarness(web_search="live" if mode == "tools" else "disabled", board=board)
    request = AgentRequest(MESSAGES, cue_prompt="Добавь иронии." if mode == "tools" else None)
    events = [event async for event in harness.stream(request)]
    assert not any(isinstance(event, VoiceCue) for event in events)
    assert [event.tool for event in events if isinstance(event, ToolStarted)] == (
        ["web", "board", "board"] if mode == "tools" else ["board"]
    )
    reports = [event.report for event in events if isinstance(event, ScreenReport)]
    if mode == "tools":
        assert [r["metric"] for r in reports] == ["tasks", "agents"]
        assert reports[0]["sampled_ms"] == reports[1]["sampled_ms"]
    else:
        assert not reports
    assert isinstance(events[-4], ToolCompleted)
    assert events[-3:-1] == [TextDelta("Привет"), TextDelta("!")]
    assert isinstance(events[-1], TurnCompleted)
    assert board.reads == (0 if mode == "malformed" else 1)
    assert_reaped(cli)


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["foreign", "write", "unconfigured"])
async def test_reject_cross_thread_and_unregistered_tools(cli, monkeypatch, mode):
    monkeypatch.setenv("FAKE_MODE", mode)
    board = Board()
    harness = CodexHarness(board=None if mode == "unconfigured" else board)
    with pytest.raises(ProviderError):
        async for _ in harness.stream(AgentRequest(MESSAGES)):
            pass
    assert not board.reads
    assert_reaped(cli)


@pytest.mark.anyio
async def test_python_dispatch_is_separate_from_board_and_does_not_echo_figure(cli, monkeypatch):
    from holostark.python_canvas import AnalysisResult

    class Runner:
        calls = 0

        async def execute(self, code, previous):
            self.calls += 1
            assert previous is None and code == "print(25)"
            axis = {"title": {"text": ""}}
            return AnalysisResult(output="25", figure={
                "data": [{"type": "bar", "name": "private chart", "x": [1], "y": [25]}],
                "layout": {"title": {"text": "Plot"}, "xaxis": axis, "yaxis": axis, "annotations": []},
            })

    monkeypatch.setenv("FAKE_MODE", "python")
    runner, board = Runner(), Board()
    harness = CodexHarness(board=board, python=runner)
    events = [event async for event in harness.stream(AgentRequest(MESSAGES))]
    assert [event.tool for event in events if isinstance(event, ToolStarted)] == ["python", "python"]
    report, = [event.report for event in events if isinstance(event, ScreenReport)]
    assert report["kind"] == "python" and report["source"] == "test"
    assert report["figure"]["data"][0]["name"] == "private chart"
    assert board.reads == 0 and runner.calls == 1
    assert_reaped(cli)

@pytest.mark.skipif(os.name != "posix", reason="POSIX agent locks")
def test_yaml_agent_uses_its_own_instructions_and_task(cli, tmp_path, monkeypatch):
    from holostark.agents import RunResult, load_agent

    monkeypatch.setenv("FAKE_MODE", "yaml")
    path = tmp_path / "author.yaml"
    path.write_text("harness: {type: codex}\ninstructions: Кратко.\ntask: Вопрос?\n", encoding="utf-8")
    agent = load_agent(path)
    assert agent.run() == RunResult.OK
    assert (tmp_path / ".author.result.txt").read_text(encoding="utf-8").strip() == "Привет!"
    assert_reaped(cli)
