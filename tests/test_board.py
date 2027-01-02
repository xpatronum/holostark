"""Projected reads and confirmed queue submissions with a synthetic board."""

import asyncio
import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from holostark import app
from holostark.analytics import BoardAnalytics
from holostark.board import BoardQuery, HoloStarReader, Workspace
from holostark.errors import ProviderError

BASE = "http://127.0.0.1:8097"
WORKSPACE = {
    "projects": [{"id": "flight", "title": "Flight", "chats": [{"run": "r1", "title": "Main"}]},
                 {"id": "work", "title": "Work", "chats": [{"run": "r2", "title": "Planning"}]}],
    "cards": [{"run": "r2", "callsign": "Red", "role": "QA", "state": "stopped", "ts": 123,
               "title": "Test release", "note": "private-note", "history": ["private-history"]}],
    "tasks": [{"run": "r1", "state": "blocked", "ts": 900, "title": "<script>unsafe()</script>",
               "owner": "Green", "result": "private-result", "body": "private-body"},
              {"run": "r2", "state": "done", "ts": 700, "title": "Finished"}],
    "events": ["private-events"], "settings": {"key": "private-key"},
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_project_statistics_share_overview_scope_without_private_details():
    snapshot = Workspace.model_validate(WORKSPACE)
    snapshot.tasks.append(snapshot.tasks[0].model_copy(update={"run": "orphan"}))
    analytics = BoardAnalytics.capture(snapshot)
    report = analytics.report()
    overview = snapshot.inspect(BoardQuery(view="overview"))
    assert report["tasks"] == overview["tasks_by_state"]
    assert report["agents"] == overview["agents_by_state"]
    assert report["completed_percent"] == 50 and report["channels"] == 2
    assert report["latest_ms"] == 900 and report["sampled_ms"] > 900
    assert "private" not in json.dumps(report) and "unsafe" not in json.dumps(report)
    selected = analytics.report("flight")
    assert selected["tasks"] == {"blocked": 1} and not selected["agents"]
    assert selected["completed_percent"] == 0 and len(selected["projects"]) == 1
    assert selected["sampled_ms"] == report["sampled_ms"]
    with pytest.raises(ProviderError):
        analytics.report("missing")
    empty = BoardAnalytics.capture(Workspace(projects=[], cards=[], tasks=[])).report()
    assert empty["completed_percent"] is None and empty["projects"] == []


def test_board_projection_filters_and_page_boundaries():
    data = Workspace.model_validate(WORKSPACE)
    assert "private" not in data.model_dump_json()
    assert data.inspect(BoardQuery(view="overview")) == {
        "projects": 2, "channels": 2, "agents_by_state": {"stopped": 1},
        "tasks_by_state": {"blocked": 1, "done": 1},
    }
    assert data.inspect(BoardQuery(view="projects"))["items"][0]["id"] == "flight"
    assert data.inspect(BoardQuery(view="agents", project="flight"))["total"] == 0
    assert data.inspect(BoardQuery(view="agents", state="stopped"))["items"][0]["agent"] == "Red"
    assert data.inspect(BoardQuery(view="tasks", project="flight"))["items"][0]["owner"] == "Green"
    assert data.inspect(BoardQuery(view="tasks", state="done"))["total"] == 1
    assert "error" in data.inspect(BoardQuery(view="tasks", project="missing"))
    data.tasks *= 16
    assert len(data.inspect(BoardQuery(view="tasks"))["items"]) == 20
    assert len(data.inspect(BoardQuery(view="tasks", offset=20))["items"]) == 12


@pytest.mark.parametrize("args", [
    {"view": "write"}, {"view": "tasks", "url": "http://example.com"},
    {"view": "overview", "reql": "update"}, {"view": "agents", "offset": -1},
])
def test_read_filters_reject_arbitrary_operations(args):
    with pytest.raises(ValidationError):
        BoardQuery.model_validate(args)


@pytest.mark.anyio
async def test_task_results_only_reach_the_interactive_screen():
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=WORKSPACE))
    for interactive in (False, True):
        board = HoloStarReader(8787, transport=transport, interactive=interactive)
        snapshot = await board.snapshot()
        assert "private-result" not in snapshot.model_dump_json()
        screen = await board.screen()
        assert ("private-result" in screen.model_dump_json()) is interactive
        if interactive:
            assert screen.tasks[0].result == "private-result"
            assert not screen.tasks[1].result


@pytest.mark.anyio
async def test_board_reads_are_coalesced_and_expired_snapshots_are_not_reused():
    calls = []

    async def respond(request):
        calls.append(request)
        assert request.method == "GET" and str(request.url) == "http://127.0.0.1:8787/api/workspace"
        if len(calls) == 1:
            await asyncio.sleep(.01)
            return httpx.Response(200, json=WORKSPACE)
        return httpx.Response(503, text="private details")

    board = HoloStarReader(8787, transport=httpx.MockTransport(respond))
    a, b = await asyncio.gather(board.snapshot(), board.snapshot())
    assert a is b and len(calls) == 1
    board._expires = 0
    with pytest.raises(ProviderError) as error:
        await board.snapshot()
    assert "private" not in str(error.value)
    assert len(calls) == 2


@pytest.mark.anyio
@pytest.mark.parametrize("status", [302, 200, 500])
async def test_no_redirects_or_raw_error_details(status):
    def handler(request):
        assert request.url.host == "127.0.0.1"
        return httpx.Response(status, headers={"location": "http://example.com"}, text="private data")

    with pytest.raises(ProviderError) as error:
        await HoloStarReader(8787, transport=httpx.MockTransport(handler)).snapshot()
    assert "private" not in str(error.value)


@pytest.mark.parametrize("enabled", [False, True])
def test_board_api_and_harness_share_the_configured_reader(tmp_path, monkeypatch, enabled):
    config = tmp_path / "console.yaml"
    config.write_text("harness: {type: codex, web_search: live}\nboard: {type: holostar, port: 9876}\n")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(config))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    monkeypatch.delenv("HOLOSTARK_PLUGINS", raising=False)
    server = app.create_app(native=False, display_factory=app.HoloStar if enabled else None)
    with TestClient(server, base_url=BASE) as client:
        status = client.get("/api/status").json()
        assert status["board"] is enabled and "9876" not in json.dumps(status)
        harness = server.state.providers.create("harness", "codex")
        assert harness.board is server.state.board
        assert harness.capabilities() == {"read_board": enabled, "web_search": "live"}
        if not enabled:
            assert harness.board is None and client.get("/api/board").status_code == 404
            assert client.get("/api/board/report").status_code == 404
            assert client.get("/assets/plotly.min.js").status_code == 404
            return
        assert status["shortcuts"]["покажи задачи"] == "tasks"
        assert "split" not in status["shortcuts"].values()
        assert status["shortcuts"]["открой аналитику"] == "analytics"
        assert client.get("/api/board/report").status_code == 403
        assert client.get("/api/board?timeline=true").status_code == 403
        assert client.get("/assets/plotly.min.js").status_code == 200
        assert client.get("/api/board").status_code == 403
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        headers = {"x-voice-token": token}
        assert client.post("/api/board", headers=headers).status_code == 405
        assert not status["backlog"] and "в бэклог" not in status["shortcuts"]
        assert client.post("/api/board/backlog", headers=headers, json={"run":"r1","text":"test"}).status_code == 404
        assert client.get("/api/board", headers={**headers, "origin": "https://example.com"}).status_code == 403
        def get_workspace(request):
            assert request.url.port == 9876 and "x-voice-token" not in request.headers
            cards = [dict(WORKSPACE["cards"][0], agent="worker-id")]
            return httpx.Response(200, json={**WORKSPACE, "cards": cards, "events": [None, *cards]})
        harness.board._transport = httpx.MockTransport(get_workspace)
        response = client.get("/api/board", headers=headers)
        assert response.status_code == 200 and "private" not in response.text
        assert len(response.json()["tasks"]) == 2
        assert "events" not in response.json()
        assert "worker-id" not in response.text
        frame = client.get("/api/board?timeline=true", headers=headers)
        assert frame.json()["cards"][0]["agent"] == "worker-id"
        assert len(frame.json()["events"]) == 1 and "private" not in frame.text
        report = client.get("/api/board/report?project=work", headers=headers)
        assert report.json()["tasks"] == {"done": 1} and "private" not in report.text
        assert client.get("/api/board/report?project=missing", headers=headers).status_code == 503
        harness.board._expires = 0
        harness.board._transport = httpx.MockTransport(lambda request: httpx.Response(503))
        assert client.get("/api/board", headers=headers).status_code == 503
        assert client.get("/api/board/report", headers=headers).status_code == 503
        assert client.get("/api/status").status_code == 200


def test_backlog_is_a_manual_action_only_and_never_retries(tmp_path, monkeypatch):
    config = tmp_path / "console.yaml"
    config.write_text("board: {type: holostar, port: 9876, backlog: true}\n")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(config))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    server = app.create_app(native=False)
    requests = []

    def submit(request):
        assert request.method == "POST" and str(request.url) == "http://127.0.0.1:9876/api/tasks"
        assert "x-voice-token" not in request.headers
        requests.append(json.loads(request.content))
        if len(requests) > 1:
            raise httpx.ReadTimeout("private")
        return httpx.Response(200, json={"state": "queued", "id": "t", "run": "r2"})

    with TestClient(server, base_url=BASE) as client:
        server.state.board._transport = httpx.MockTransport(lambda _: httpx.Response(200, json=WORKSPACE))
        server.state.backlog._transport = httpx.MockTransport(submit)
        status = client.get("/api/status").json()
        assert status["backlog"] and status["shortcuts"]["в бэклог"] == "backlog"
        assert not hasattr(server.state.providers.create("harness", "codex").board, "enqueue")
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        with client.websocket_connect("ws://127.0.0.1:8097/dialogue", headers={"origin": BASE}) as ws:
            ws.send_json(dict(token=token, speech="off"))
            assert ws.receive_json()["type"] == "ready"
            ws.send_json(dict(type="ask", text="Джарвис, в бэклог"))
            assert ws.receive_json() == {"type": "navigate", "view": "backlog"}
            assert ws.receive_json() == {"type": "cancelled"}
        headers = {"x-voice-token": token}
        path = "/api/board/backlog"
        task = {"run": "r2", "text": "Проверить " + "я" * 210}
        assert client.post(path, json=task).status_code == 403
        assert client.post(path, headers={**headers, "origin":"https://other.invalid"}, json=task).status_code == 403
        assert client.post(path, headers=headers, json={**task, "agent":"any"}).status_code == 422
        assert client.post(path, headers=headers, json={**task, "run":"unknown"}).status_code == 503
        assert not requests
        assert client.post(path, headers=headers, json=task).status_code == 204
        assert requests == [{"run":"r2", "body":task["text"], "title":task["text"][:139] + "…"}]
        assert server.state.board._expires == 0
        result = client.post(path, headers=headers, json={"run":"r1", "text":"Other"})
        assert result.status_code == 503 and "private" not in result.text and len(requests) == 2
