"""Exercise the actual console and harness factories with offline endpoints."""
import asyncio
import json
import re
from contextlib import contextmanager

from fastapi.testclient import TestClient
import httpx
import pytest

from holostark.harness.mask import (
    ApprovalRequired, IAgentHarness, SubagentStarted, TextDelta,
    ToolCompleted, ToolStarted, TurnCompleted,
)
from holostark.app import create_app
from holostark.registry import Registry
from holostark.tts.mask import ISpeechProvider


BASE = "http://127.0.0.1:8097"


@contextmanager
def connection(client, harness="direct", speech="off"):
    token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
    with client.websocket_connect("ws://127.0.0.1:8097/dialogue", headers={"origin": BASE}) as ws:
        ws.send_json(dict(token=token, harness=harness, speech=speech))
        assert ws.receive_json()["type"] == "ready"
        yield ws


def turn(ws, text, expected="done"):
    ws.send_json(dict(type="ask", text=text))
    events = []
    for _ in range(20):
        frame = ws.receive()
        if "bytes" in frame:
            assert frame["bytes"] == b"\x00\x01"
            continue
        event = json.loads(frame["text"])
        assert event["type"] != "speech_error"
        events.append(event)
        if event["type"] in ("done", "error"):
            assert event["type"] == expected
            return events
    raise AssertionError("Turn did not end")


@pytest.mark.parametrize("history", [0, 1, 6])
def test_direct_session_history_and_failure(monkeypatch, tmp_path, history):
    path = tmp_path / "direct.yaml"
    path.write_text(f"""history_turns: {history}
harness:
  type: direct
llm:
  type: openai_compatible
  model: test-model
  base_url: http://test.invalid/v1
  api_key: ${{TEST_LLM_KEY}}
  extra_body:
    chat_template_kwargs:
      enable_thinking: false
""")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(path))
    monkeypatch.setenv("TEST_LLM_KEY", "secret-value")
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    monkeypatch.setenv("HOLOSTAR_INBOX", str(tmp_path))
    requests = []

    async def serve(self, request):
        assert request.url == "http://test.invalid/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer secret-value"
        body = json.loads(request.content)
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        messages = body["messages"]
        assert messages[0]["role"] == "system"
        requests.append([m["content"] for m in messages[1:]])
        data = 'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n'
        if messages[-1]["content"] != "fail":
            data += "data: [DONE]\n\n"
        return httpx.Response(200, text=data)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", serve)
    with TestClient(create_app(native=False), base_url=BASE) as client:
        status = client.get("/api/status").text
        assert all(value not in status for value in ("secret-value", "test.invalid", "test-model"))
        with connection(client) as first, connection(client) as second:
            for n in range(8):
                turn(first, str(n))
                assert requests[-1] == [
                    item for i in range(max(n - history, 0), n) for item in (str(i), "OK")
                ] + [str(n)]
            turn(second, "other")
            assert requests[-1] == ["other"]
            turn(first, "fail", expected="error")
            turn(first, "after")
            assert requests[-1][:-1] == requests[-2][:-1]
            first.send_json({"type": "reset"})
            assert first.receive_json()["type"] == "cancelled"
            turn(first, "fresh")
            assert requests[-1] == ["fresh"]


def test_activity_and_approval_never_reach_voice_or_history(monkeypatch):
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    monkeypatch.delenv("HOLOSTARK_CONFIG", raising=False)
    stages, spoken, histories, closed = [], [], [], []

    class Agent(IAgentHarness):
        async def stream(self, request):
            histories.append([m["content"] for m in request.messages[1:-1]])
            query = request.messages[-1]["content"]
            request.messages[-1]["content"] = "mutated"
            if query == "action":
                yield ApprovalRequired()
            elif query == "incomplete":
                yield TextDelta("Partial")
                return
            elif query == "invalid":
                yield TurnCompleted()
            else:
                yield ToolStarted()
                yield SubagentStarted()
                yield ToolCompleted()
            yield TextDelta("Visible.")
            yield TurnCompleted()

        async def cancel(self):
            closed.append("cancel")

        async def close(self):
            closed.append("close")

    class Voice(ISpeechProvider):
        sample_rate = 24000

        async def stream(self, text):
            spoken.append(text)
            yield b"\x00\x01"

    registry = Registry()
    registry.add("harness", "mine", "Agent", Agent)
    registry.add("speech", "test", "Speech", Voice)
    app = create_app(native=False, providers=registry, events=lambda: stages.append)
    with TestClient(app, base_url=BASE) as client, connection(client, "mine", "test") as ws:
        events = turn(ws, "start")
        assert [e for e in events if e["type"] == "activity"] == [
            {"type": "activity", "stage": stage}
            for stage in ("tool_started", "subagent_started", "tool_completed")
        ]
        assert [e["text"] for e in events if e["type"] == "delta"] == ["Visible."]
        assert stages == ["inspect", "tool_started", "subagent_started", "tool_completed", "done"]
        events = turn(ws, "action", "error")
        assert [e["type"] for e in events] == ["turn", "activity", "error"]
        assert stages[-2:] == ["approval_required", "blocked"]
        turn(ws, "incomplete", "error")
        turn(ws, "invalid", "error")
        turn(ws, "end")
        assert histories[-1] == ["start", "Visible."]
        assert spoken == ["Visible.", "Visible."]
    assert closed == ["cancel", "cancel", "close"]


@pytest.mark.parametrize("action", ["cancel", "reset", "replace", "approval"])
def test_hermes_stop_outcome_survives_transition(monkeypatch, action):
    import asyncio
    from holostark.harness.hermes import HermesHarness

    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    monkeypatch.delenv("HOLOSTARK_CONFIG", raising=False)
    stops, requests = [], []

    class Pending(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"event":"tool.started"}\n\n'
            await asyncio.Event().wait()

    async def gateway(request):
        path = request.url.path
        if path == "/v1/runs":
            requests.append(json.loads(request.content))
            return httpx.Response(202, json={"run_id": str(len(requests))})
        if path == "/v1/runs/1/stop":
            stops.append(path)
            return httpx.Response(503, text="private")
        if path == "/v1/runs/1/events":
            if action == "approval":
                return httpx.Response(200, text='data: {"event":"approval.request"}\n\n')
            return httpx.Response(200, stream=Pending())
        assert path == "/v1/runs/2/events"
        return httpx.Response(200, text='data: {"event":"run.completed","output":"OK"}\n\n')

    registry = Registry()
    registry.add("harness", "hermes", "Hermes", lambda: HermesHarness(
        base_url="http://gateway.invalid/v1", transport=httpx.MockTransport(gateway)))
    app = create_app(native=False, providers=registry, events=lambda: lambda stage: None)
    with TestClient(app, base_url=BASE) as client, connection(client, "hermes") as ws:
        ws.send_json(dict(type="ask", text="first"))
        assert ws.receive_json()["type"] == "turn"
        assert ws.receive_json()["type"] == "activity"
        if action == "replace":
            events = turn(ws, "second")
            result = events[0]
            assert result["type"] == "turn"
        else:
            if action != "approval":
                ws.send_json(dict(type=action))
            result = ws.receive_json()
            assert result["type"] == ("error" if action == "approval" else "cancelled")
            events = turn(ws, "second")
            assert "remote_status" not in events[0]
        assert result["remote_status"] == "unconfirmed"
        assert "private" not in str(result)
        assert events[-1] == {"type": "done"}
        assert stops == ["/v1/runs/1/stop"]
        assert requests[-1]["conversation_history"] == []


def test_failing_activity_sink_keeps_reply_private_and_complete(monkeypatch, caplog):
    monkeypatch.setenv("HOLOSTARK_MIC", "off")

    def offline(stage):
        raise RuntimeError("private information")

    class Agent(IAgentHarness):
        async def stream(self, request):
            yield ToolStarted()
            yield TextDelta("Ready.")
            yield TurnCompleted()

    registry = Registry()
    registry.add("harness", "mine", "Agent", Agent)
    app = create_app(native=False, providers=registry, events=lambda: offline)
    with TestClient(app, base_url=BASE) as client, connection(client, "mine") as ws:
        events = turn(ws, "start")
        assert events[-1] == {"type": "done"}
        assert "private information" not in str(events) + caplog.text


@pytest.mark.parametrize("protocol", ["openai_compatible", "anthropic"])
def test_secondary_model_receives_only_current_request(monkeypatch, tmp_path, protocol):
    path = tmp_path / "voice.yaml"
    path.write_text(f"""speech:
  model_cues: {{detail: 1}}
  cue_provider:
    mode: parallel
    llm:
      type: {protocol}
      base_url: http://cue.invalid/v1
      model: cue-model
      api_key: ${{CUE_KEY}}
      max_tokens: 40
""")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(path))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    monkeypatch.setenv("CUE_KEY", "cue-secret")
    spoken, queries, prompts = [], [], []

    async def serve(self, request):
        body = json.loads(request.content)
        queries.append([m["content"] for m in body["messages"] if m["role"] == "user"])
        assert "previous" not in str(body) and "answer" not in str(body)
        assert body["model"] == "cue-model" and body["max_tokens"] == 40
        if protocol == "openai_compatible":
            assert request.url.path == "/v1/chat/completions"
            assert request.headers["authorization"] == "Bearer cue-secret"
            data = 'data: {"choices":[{"delta":{"content":"VOICE: Checking totals."}}]}\n\ndata: [DONE]\n\n'
        else:
            assert request.url.path == "/v1/messages"
            assert request.headers["x-api-key"] == "cue-secret"
            data = ('data: {"type":"content_block_delta","delta":{"type":"text_delta",'
                    '"text":"VOICE: Checking totals."}}\n\ndata: {"type":"message_stop"}\n\n')
        return httpx.Response(200, text=data)

    played = asyncio.Event()

    class Agent(IAgentHarness):
        supports_voice_cues = True

        async def stream(self, request):
            prompts.append(request.cue_prompt)
            if request.messages[-1]["content"] == "current":
                yield ToolStarted("board")
                await asyncio.wait_for(played.wait(), 2)
            yield TextDelta("answer.")
            yield TurnCompleted()

    class Voice(ISpeechProvider):
        sample_rate = 16000

        async def stream(self, text):
            spoken.append(text)
            yield b"\x00\x01"
            played.set()

    registry = Registry()
    registry.add("harness", "test", "Main", Agent)
    registry.add("speech", "test", "Speech", Voice)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", serve)
    with TestClient(create_app(native=False, providers=registry), base_url=BASE) as client:
        status = client.get("/api/status").text
        assert all(value not in status for value in ("cue.invalid", "cue-model", "cue-secret"))
        with connection(client, "test") as ws:
            turn(ws, "previous")
            ws.send_json(dict(type="provider", kind="speech", key="test"))
            assert ws.receive_json()["type"] == "provider"
            events = turn(ws, "current")
            assert "Checking totals." not in str(events)
            assert [e.get("cue", False) for e in events if e["type"] == "audio"] == [True, False]
    assert queries == [["current"]]
    assert prompts == [None, None]
    assert spoken == ["Checking totals.", "answer."]
