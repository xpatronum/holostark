"""Loopback protocol, retries and tool transparency, using a synthetic in-memory console."""

import asyncio
import json

import httpx
import pytest

from holostark_tracing import Activity, HoloStarkBoard


class Console:
    def __init__(self):
        self.events = []
        self.batches = []
        self.requests = []
        self.receipt = {}
        self.issued = 0
        self.failures = []

    def __call__(self, request):
        assert request.url.host == "127.0.0.1" and request.url.port == 8097
        if request.url.path == "/":
            assert request.method == "GET"
            self.issued += 1
            return httpx.Response(200, text=f'<meta name="voice-token" content="{self.issued}">')
        assert request.method == "POST"
        assert request.headers.get("origin") == "http://127.0.0.1:8097"
        self.requests.append((request.headers["x-voice-token"], request.content))
        body = json.loads(request.content)
        if request.url.path == "/api/workspace/activity":
            self.events.append(body)
            reply = body
        else:
            assert request.url.path == "/api/workspace/traces"
            self.batches.append(body)
            reply = dict(run=body["run"], execution=body["execution"], accepted=len(body["events"]), inserted=0)
        if self.failures:
            failure = self.failures.pop(0)
            if isinstance(failure, BaseException):
                raise failure
            return httpx.Response(failure)
        return httpx.Response(200, json=reply | self.receipt)

    @property
    def traces(self):
        return [event for batch in self.batches for event in batch["events"]]


@pytest.fixture
async def connected():
    console = Console()
    async with HoloStarkBoard(transport=httpx.MockTransport(console)) as client:
        yield console, client


async def test_nested_executions_with_independent_usage_and_trace_ids(connected):
    console, client = connected
    job = Activity(client, "search", "lead", "Build index", task_id="task1")
    with pytest.raises(RuntimeError):
        job.child("ranker", "Rank results")
    await job.start()
    child = job.child("ranker", "Rank results", model="model-a")
    await child.start()
    async with child.tool("lookup", label="Look up documents"):
        await child.progress("Scored batch", usage={"input_tokens": 10, "output_tokens": 2})
    await child.finish("Ranked documents")
    await job.finish("Ready")
    with pytest.raises(RuntimeError):
        await child.progress("Too late")
    start, rank, progress, result, end = console.events
    assert start["execution"] == end["execution"] == rank["parent"] == job.execution
    assert all(e["execution"] == child.execution for e in [rank, progress, result])
    assert [event["seq"] for event in console.events] == [0, 0, 1, 2, 1]
    assert [e["task_id"] for e in console.events if "task_id" in e] == ["task1"]
    assert [e["usage"] for e in console.events if "usage" in e] == [{"input_tokens": 10, "output_tokens": 2}]
    assert console.batches[0]["execution"] == job.execution
    assert all(batch["execution"] == child.execution for batch in console.batches[1:])
    link, call, reply = console.traces
    assert link["kind"] == "agent.link" and link["target_execution"] == child.execution
    assert call["span_id"] == reply["span_id"]
    assert reply["outcome"] == "ok" and reply["duration_ms"] >= 0


async def test_retry_unchanged_after_refresh_once_without_loading_board(connected):
    console, client = connected
    job = Activity(client, "search", "lead", "Build index", trace_tools=False)
    await job.start()
    console.failures = [403]
    await job.status("Checking results", state="blocked")
    console.failures = [403, 403]
    with pytest.raises(httpx.HTTPStatusError):
        await job.finish("Done")
    assert [key for key, _ in console.requests] == ["1", "1", "2", "2", "3"]
    assert console.requests[1][1] == console.requests[2][1]
    assert console.requests[3][1] == console.requests[4][1]
    assert not console.traces


async def test_failed_receipts_and_concurrent_status_updates(connected):
    console, client = connected
    job = Activity(client, "search", "lead", "Build index")
    console.failures = [httpx.ReadTimeout("missing receipt")]
    with pytest.raises(httpx.ReadTimeout):
        await job.start()
    with pytest.raises(RuntimeError):
        await job.start("Different")
    await job.start()
    assert console.events[0] == console.events[1]
    await asyncio.gather(*(job.progress(str(i)) for i in range(10)))
    assert [event["seq"] for event in console.events[1:]] == list(range(11))
    console.receipt = {"seq": False}
    with pytest.raises(RuntimeError, match="receipt"):
        await job.progress("Almost there")
    with pytest.raises(RuntimeError, match="receipt"):
        await job.finish("Ready")
    with pytest.raises(RuntimeError):
        await job.progress("Cannot reopen")
    console.receipt.clear()
    await job.finish("Ready")
    assert [event["seq"] for event in console.events[-3:]] == [11, 12, 12]
    assert console.events[-1] == console.events[-2]


async def test_reject_raw_fields_and_mismatched_receipts(connected):
    console, client = connected
    call = dict(kind="tool.start", span_id="one", ts=10, tool="search")
    for batch in ([], [call] * 129, [dict(call, arguments="private")], [dict(call, label={"prompt": "private"})]):
        with pytest.raises(ValueError):
            await client.trace("search", "step", batch)
    with pytest.raises(ValueError):
        await client.activity({"prompt": "private"})
    assert not console.requests
    for console.receipt in ({"run": "other"}, {"execution": "other"}, {"accepted": True}, {"inserted": 2}):
        with pytest.raises(RuntimeError, match="receipt"):
            await client.trace("search", "step", [call])


async def test_tool_error_and_cancellation_survive_trace_failures(connected):
    console, client = connected
    job = Activity(client, "search", "lead", "Build index")
    await job.start()
    console.failures = [httpx.ReadTimeout("lost")]
    with pytest.raises(ValueError, match="private"):
        async with job.tool("index"):
            raise ValueError("private")
    console.failures = [asyncio.CancelledError()]
    with pytest.raises(asyncio.CancelledError):
        async with job.tool("lookup"):
            pytest.fail("A cancelled operation should not run")
    start, replay, error, second, retry, cancelled = console.traces
    assert start == replay and second == retry
    assert error["outcome"] == "error" and cancelled["outcome"] == "cancelled"
    assert "private" not in repr(console.batches)


@pytest.mark.parametrize("unsafe", ["sk-" + "x" * 10, "gh" + "p_" + "x" * 14, "@example", "0" * 10])
async def test_sensitive_identifiers_and_labels_are_rejected_before_authorization(connected, unsafe):
    console, client = connected
    job = Activity(client, "search", unsafe, "Build index")
    with pytest.raises(ValueError):
        await job.start()
    event = dict(kind="agent.link", span_id="one", ts=10, relation="spawn", target="ranker")
    for key in ["span_id", "target", "target_execution"]:
        with pytest.raises(ValueError):
            await client.trace("search", "step", [event | {key: unsafe}])
    for run, execution in [(unsafe, "step"), ("search", unsafe)]:
        with pytest.raises(ValueError):
            await client.trace(run, execution, [event])
    call = dict(kind="tool.start", span_id="two", ts=10, tool="search")
    for key in ["label", "tool"]:
        with pytest.raises(ValueError):
            await client.trace("search", "step", [call | {key: unsafe}])
    assert not console.requests and not console.issued
