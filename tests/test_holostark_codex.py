"""Private stdio tests. No CLI login, network, GPU, or installed model required."""

import asyncio
from contextlib import aclosing
import sys

import pytest

from src.harness.codex import CodexHarness
from src.harness.mask import AgentRequest, ApprovalRequired, TextDelta, TurnCompleted
from src.holostark.errors import ProviderError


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
read("initialize")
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
    notify("item/started", item={"id": "a", "type": "agentMessage", "phase": "commentary"})
    notify("item/agentMessage/delta", itemId="a", delta="commentary")
    notify("item/reasoning/textDelta", itemId="r", delta="reasoning")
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
