"""Offline Hermes gateway contract tests."""
import asyncio
import json

import httpx
import pytest

from src.harness.hermes import HermesHarness
from src.harness.mask import (
    AgentRequest, ApprovalRequired, SubagentStarted, TextDelta,
    ToolCompleted, ToolStarted, TurnCompleted,
)
from src.holostark.errors import ProviderError


REQUEST = AgentRequest([
    {"role": "system", "content": "Answer briefly."},
    {"role": "user", "content": "Hello."},
    {"role": "assistant", "content": "Hi!"},
    {"role": "user", "content": "Ready?"},
])


def frame(event, **fields):
    data = {"event": event, "run_id": "run_1", **fields}
    return f"data: {json.dumps(data)}\n\n"


def gateway(events, *, key=None, model=None):
    calls = []

    def handle(request):
        path = request.url.path
        calls.append((request.method, path))
        assert request.headers.get("authorization") == (f"Bearer {key}" if key else None)
        if path == "/v1/runs":
            expected = {"input": "Ready?", "instructions": "Answer briefly.",
                        "conversation_history": REQUEST.messages[1:-1]}
            if model:
                expected["model"] = model
            assert json.loads(request.content) == expected
            return httpx.Response(202, json={"run_id": "run_1", "status": "started"})
        if path == "/v1/runs/run_1/events":
            assert request.headers["accept"] == "text/event-stream"
            if isinstance(events, httpx.AsyncByteStream):
                return httpx.Response(200, stream=events)
            return httpx.Response(200, text=events)
        assert path == "/v1/runs/run_1/stop"
        return httpx.Response(200, json={"status": "stopping"})

    return HermesHarness(base_url="http://gateway/v1/", api_key=key, model=model,
                         transport=httpx.MockTransport(handle)), calls


async def collect(harness):
    return [event async for event in harness.stream(REQUEST)]


def test_stream_only_visible_text_and_typed_activity():
    harness, calls = gateway(
        frame("tool.started", preview="private arguments")
        + frame("subagent.start")
        + frame("subagent.complete", summary="private")
        + frame("tool.completed", preview="private result")
        + frame("message.interim", text="private")
        + frame("reasoning.delta", delta="private")
        + frame("message.delta", delta="<thi")
        + frame("message.delta", delta="nk>private</think>Yes")
        + frame("message.delta", delta=".")
        + frame("run.completed", output="Yes."),
        key="example", model="route",
    )
    events = asyncio.run(collect(harness))
    assert [type(event) for event in events] == [
        ToolStarted, SubagentStarted, ToolCompleted, TextDelta, TextDelta, TurnCompleted,
    ]
    assert events[3:5] == [TextDelta("Yes"), TextDelta(".")]
    assert calls == [("POST", "/v1/runs"), ("GET", "/v1/runs/run_1/events")]


def test_final_only():
    harness, _ = gateway(frame("run.completed", output="<thinking>hidden</thinking>Yes"))
    result = asyncio.run(collect(harness))
    assert result[0] == TextDelta("Yes")
    assert isinstance(result[1], TurnCompleted)


@pytest.mark.parametrize("events,stop", [
    (frame("run.failed", error="private"), False),
    (frame("run.cancelled"), False),
    (frame("run.interrupted"), False),
    (frame("run.completed"), False),
    (frame("message.delta", delta="partial"), True),
    (frame("replay.truncated"), True),
    ("data: private\n\n", True),
])
def test_failure_never_commits_or_leaks(events, stop):
    harness, calls = gateway(events)
    with pytest.raises(ProviderError) as error:
        asyncio.run(collect(harness))
    assert "private" not in str(error.value)
    assert (calls[-1] == ("POST", "/v1/runs/run_1/stop")) is stop


def test_stop_before_reporting_approval():
    harness, calls = gateway(frame("approval.request", command="private"))

    async def check():
        stream = harness.stream(REQUEST)
        assert isinstance(await anext(stream), ApprovalRequired)
        assert calls[-1] == ("POST", "/v1/runs/run_1/stop")
        with pytest.raises(ProviderError):
            await anext(stream)

    asyncio.run(check())
    assert len(calls) == 3


@pytest.mark.parametrize("action", ["cancel", "close", "aclose"])
def test_interrupt_stops_once(action):
    harness, calls = gateway(frame("message.delta", delta="Yes") + frame("run.completed"))

    async def check():
        stream = harness.stream(REQUEST)
        assert await anext(stream) == TextDelta("Yes")
        if action != "aclose":
            await getattr(harness, action)()
        await stream.aclose()
        await harness.close()

    asyncio.run(check())
    assert calls[2:] == [("POST", "/v1/runs/run_1/stop")]


def test_task_cancellation_stops_remote_run():
    class Waiting(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield frame("tool.started").encode()
            await asyncio.Event().wait()

    harness, calls = gateway(Waiting())

    async def check():
        stream = harness.stream(REQUEST)
        await anext(stream)
        task = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(check())
    assert calls[2:] == [("POST", "/v1/runs/run_1/stop")]


def test_cancel_during_creation_stops_as_soon_as_id_arrives():
    async def check():
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def handle(request):
            calls.append(request.url.path)
            if request.url.path == "/v1/runs":
                started.set()
                await release.wait()
                return httpx.Response(202, json={"run_id": "run_1"})
            return httpx.Response(200)

        harness = HermesHarness(base_url="http://gateway/v1", api_key=None,
                                transport=httpx.MockTransport(handle))
        task = asyncio.create_task(collect(harness))
        await started.wait()
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert calls == ["/v1/runs", "/v1/runs/run_1/stop"]

    asyncio.run(check())


@pytest.mark.parametrize("response", [
    httpx.Response(403, text="private"),
    httpx.Response(202, json={"run_id": "../private"}),
])
def test_bad_creation_response_is_safe(response):
    harness = HermesHarness(base_url="http://gateway/v1", api_key="private",
                            transport=httpx.MockTransport(lambda request: response))
    with pytest.raises(ProviderError) as error:
        asyncio.run(collect(harness))
    assert "private" not in str(error.value)
