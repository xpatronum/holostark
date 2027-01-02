"""Opt-in local end-to-end checks. Never write to the configured workspace database."""

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import httpx
import pytest


@pytest.fixture
def hub(monkeypatch):
    port = os.getenv("HOLOSTARK_TEST_DB_PORT")
    if not port:
        pytest.skip("Set HOLOSTARK_TEST_DB_PORT to a local RethinkDB port")
    from rethinkdb import RethinkDB

    from holostark.hub import cli

    r = RethinkDB()
    name = "test_hub_" + uuid4().hex
    with (
        tempfile.TemporaryDirectory(dir="/tmp") as tmp,
        r.connect(host="127.0.0.1", port=int(port), timeout=4) as conn,
    ):
        work = Path(tmp)
        sock = work / "api.sock"
        monkeypatch.setenv("HOLOSTARK_SOCKET", str(sock))
        monkeypatch.setenv("RETHINK_DB", name)
        monkeypatch.setenv("RETHINK_PORT", port)
        for key in ["HOLOSTARK_RUN", "HOLOSTARK_HUB_EXTENSION", "RETHINK_PASSWORD", "RETHINK_USER"]:
            monkeypatch.delenv(key, raising=False)
        r.db_create(name).run(conn)
        server = None
        try:
            event = {"agent_type": "explorer", "agent_id": "a", "session_id": "s", "cwd": tmp}
            for phase in ["SubagentStart", "SubagentStop"]:
                subprocess.run(
                    [sys.executable, "-I", "-B", cli.__file__, "hook"],
                    check=True,
                    input=json.dumps(dict(event, hook_event_name=phase, last_assistant_message="secret")),
                    text=True,
                    capture_output=True,
                    timeout=4,
                )
            pending = sorted((work / "events").glob("*.json"))
            assert len(pending) == 2
            start = json.loads(pending[0].read_text())
            assert "secret" not in str(start)
            server = subprocess.Popen([sys.executable, "-B", "-m", "holostark.hub"])
            with httpx.Client(
                transport=httpx.HTTPTransport(uds=str(sock)), base_url="http://127.0.0.1"
            ) as client:
                for _ in range(120):
                    if server.poll() is not None:
                        raise RuntimeError("The hub stopped")
                    try:
                        ready = sock.is_socket() and client.get("/readyz").is_success
                    except httpx.ConnectError:
                        # bind() creates the socket file just before listen().
                        ready = False
                    if ready and not list((work / "events").glob("*.json")):
                        break
                    time.sleep(0.15)
                else:
                    pytest.fail("The hub never recovered its queued events")
                res = client.post("/api/status", json=start)
                assert res.json() == {"updated": False}
                board = client.get("/api/board", params={"run": start["run"]}).json()
                assert [v["state"] for v in board["events"]] == ["stopped", "working"]
                assert r.db(name).table("executions").count().run(conn) == 1
                yield client, sock
        finally:
            if server:
                server.terminate()
                server.wait(timeout=12)
            r.db_drop(name).run(conn)


@pytest.mark.parametrize(
    ("template", "summary"), [("telegram", "mode=sample posts=2 matches=1"), ("yaml", "pending=0")]
)
def test_generated_agent_publishes_to_the_existing_workspace(hub, tmp_path, monkeypatch, template, summary):
    client, socket = hub
    for key in ("RUN", "AGENT_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOLOSTARK_AGENTS_DIR", str(tmp_path / "agents"))
    command = [sys.executable, "-B", "-m", "holostark.hub.cli"]

    def invoke(*args):
        subprocess.run([*command, *args], check=True, timeout=8, capture_output=True)

    invoke("new", "news", "--template", template, "--run", "channel")
    invoke("run", "news")
    assert not client.get("/api/board?run=channel").json()["cards"]
    invoke("run", "news", "--publish")
    invoke("run", "news", "--publish")
    for _ in range(60):
        board = client.get("/api/board?run=channel").json()
        if len(board["events"]) == 6:
            break
        time.sleep(.1)
    assert not list((socket.parent / "events").glob("*.json"))
    assert len(board["cards"]) == 1
    assert len(board["events"]) == 6
    card = board["cards"][0]
    assert (card["run"], card["agent"], card["state"]) == ("channel", "news", "done")
    assert summary in card["note"]
    assert "Python release notes" not in str(board)
    history = client.get("/api/executions", params={"run": "channel", "agent": "news"}).json()["items"]
    assert len(history) == 2
    assert all(row["mode"] == "sdk" and row["state"] == "done" for row in history)
    assert not client.get("/api/executions", params={"run": "channel", "agent": "other"}).json()["items"]
    assert client.get("/api/executions", params={"agent": "news"}).status_code == 422

    from fastapi.testclient import TestClient

    from holostark.app import create_app
    from holostark.config import ConsoleConfig

    config = ConsoleConfig.model_validate({
        "board": {"type": "workspace", "interactive": True, "socket": str(socket),
                  "agent_directory": str(tmp_path / "agents")},
        "microphone": {"enabled": False},
    })
    with TestClient(create_app(native=False, console_config=config), base_url="http://127.0.0.1:8097") as console:
        headers = {"x-voice-token": re.search('name="voice-token" content="([^"]+)', console.get("/").text)[1]}
        catalog = "/api/workspace/catalog"
        row, = console.get(catalog + "?run=channel", headers=headers).json()["items"]
        assert set(row["sources"]) == {"workspace", "local"}
        runs = console.get(catalog + "/history?run=channel&agent=news", headers=headers).json()["items"]
        # Two sent passes, one offline. Never count the sent passes twice.
        assert len(runs) == 3
        published = [r for r in runs if "workspace" in r["sources"]]
        assert {r["execution"] for r in published} == {r["execution_id"] for r in history}
        assert all("local" in r["sources"] for r in published)


def test_interrupted_sdk_pass_beats_its_delayed_workspace_echo_only(hub, tmp_path):
    from unittest.mock import patch

    from fastapi.testclient import TestClient

    from holostark.app import create_app
    from holostark.config import ConsoleConfig
    from holostark.agents import load_agent
    from holostark.agents.scaffold import create

    client, socket = hub
    spec = create(tmp_path, "poll", "channel", "Poll", "basic")
    outbox = []

    def interrupt(event):
        outbox.append(event)
        raise ConnectionError

    worker = load_agent(spec, interrupt)
    with patch("holostark.agents.runtime.time") as clock, pytest.raises(ConnectionError):
        clock.time_ns.return_value = 1_000_000
        worker.run()
    with pytest.raises(ValueError, match="no longer owns"):
        worker.progress("Too late")
    # The hub receives the queued start after the SDK already released the lock.
    start, = outbox
    assert client.post("/api/status", json=start).json()["updated"]
    config = ConsoleConfig.model_validate({
        "board": {"type": "workspace", "interactive": True, "socket": str(socket),
                  "agent_directory": str(tmp_path)},
        "microphone": {"enabled": False},
    })
    with TestClient(create_app(native=False, console_config=config), base_url="http://127.0.0.1:8097") as console:
        headers = {"x-voice-token": re.search('name="voice-token" content="([^"]+)', console.get("/").text)[1]}
        catalog = "/api/workspace/catalog"
        row, = console.get(catalog + "?run=channel", headers=headers).json()["items"]
        run, = console.get(catalog + "/history?run=channel&agent=poll", headers=headers).json()["items"]
        assert set(run["sources"]) == {"workspace", "local"}
        assert row["report"]["state"] == run["state"] == "stopped"
        assert row["report"]["note"] == run["note"] == "Run ended without a final report"

        other = dict(start, delivery_id=uuid4().hex, note="Restarted elsewhere")
        assert client.post("/api/status", json=other).json()["updated"]
        console.app.state.board.invalidate()
        row, = console.get(catalog + "?run=channel", headers=headers).json()["items"]
        assert row["report"]["state"] == "working"
        assert row["report"]["note"] == "Restarted elsewhere"


def test_native_hub(hub):
    client, _ = hub
    identity = {"run": "demo", "agent": "research"}
    assert client.post(
        "/api/status", json=dict(identity, state="working", note="Ready", start_hook="hermes")
    ).is_success
    assert client.post("/api/status", json=dict(identity, state="done", note="Complete")).is_success
    assert client.post(
        "/api/status", json=dict(identity, state="stopped", note="Stop", if_active=True)
    ).json() == {"updated": False}
    recent = client.get("/api/executions", params={"run": "demo"}).json()["items"]
    assert len(recent) == 1 and recent[0]["state"] == "done"
    assert client.get("/api/workspace", params={"run": "demo"}).json()["cards"][0]["agent"] == "research"
    assert client.post("/api/status", json={}, headers={"origin": "http://invalid.local"}).status_code == 403
    counts = {"discovered": 8, "recent": 3, "eligible": 0}
    item = {
        **identity,
        "mode": "live",
        "state": "done",
        "execution_id": "scan",
        "started_ms": 1,
        "updated_ms": 2,
        "discovery": counts,
    }
    assert client.post("/api/executions", json=item).is_success
    saved = client.get("/api/executions", params={"run": "demo"}).json()["items"]
    assert next(row for row in saved if row["execution_id"] == "scan")["discovery"] == counts
    item["discovery"]["query"] = "private content"
    rejected = client.post("/api/executions", json=item)
    assert rejected.status_code == 422 and "private content" not in rejected.text
    assert client.get("/").status_code == 404


@pytest.mark.skipif(os.getenv("HOLOSTARK_TEST_CODEX") != "yes", reason="Uses the local Codex subscription")
def test_real_codex_delegation(hub):
    from holostark.harness.mask import AgentRequest, SubagentStarted
    from holostark.jobs import build_workers
    from holostark.config import ConsoleConfig
    from holostark.registry import build_registry

    client, sock = hub
    config = ConsoleConfig.model_validate(
        {
            "board": {"type": "workspace", "socket": str(sock), "interactive": True},
            "delegation": {"codex": {"type": "codex"}, "limit": 1, "run": "research"},
            "microphone": {"enabled": False},
        }
    )

    async def verify():
        workers = build_workers(config)
        assistant = build_registry(config, workers=workers).create("harness")
        try:
            request = AgentRequest(
                [
                    {
                        "role": "user",
                        "content": "Запусти ровно одного агента Codex инструментом manage_agents. Поручи ему посчитать 17 умножить на 19 и записать результат цифрами. "
                        "Не вычисляй сам, не используй интернет. Дождись его отчёта через wait.",
                    }
                ]
            )
            events = [e async for e in assistant.stream(request)]
            assert sum(isinstance(e, SubagentStarted) for e in events) == 1
            [job] = workers.jobs.values()
            await job.task
            assert job.state == "done"
            answer = job.history[-1]["content"]
            assert "323" in answer or "триста двадцать три" in answer.casefold()
            return job.key, answer
        finally:
            await workers.close()
            await assistant.close()

    key, answer = asyncio.run(verify())
    rows = client.get("/api/posts", params={"run": "research", "agent": key}).json()
    assert [row["text"] for row in rows if row["kind"] == "report"] == [answer]
    assert client.get("/api/board?run=research").json()["cards"][0]["state"] == "done"


def test_terminal_retry_uses_the_matching_invocation(hub):
    from holostark.jobs import Assignment, Job, WorkspaceRegistry
    from holostark.errors import ProviderError

    client, sock = hub
    online = WorkspaceRegistry(0, socket=str(sock))
    offline = WorkspaceRegistry(0, socket=str(sock.with_name("disconnected.sock")))
    job = Job("retry", Assignment(provider="codex", title="Example", task="work"))

    async def verify():
        await online.publish(job, "working", "Started")
        first = job.invocation
        with pytest.raises(ProviderError):
            await offline.publish(job, "stopped", "Stopped")
        for _ in range(60):
            cards = client.get("/api/board?run=retry").json()["cards"]
            if cards[0]["state"] == "stopped":
                break
            await asyncio.sleep(0.1)
        else:
            pytest.fail("Pending stop was not delivered")
        await online.publish(job, "working", "Restarted")
        assert first != job.invocation
        late = {
            "run": job.run,
            "agent": job.key,
            "state": "blocked",
            "note": "Late result",
            "delivery_id": uuid4().hex,
            "if_invocation": first,
        }
        assert client.post("/api/status", json=late).json() == {"updated": False}
        assert client.get("/api/board?run=retry").json()["cards"][0]["state"] == "working"
        await online.publish(job, "done", "Complete")
        rows = client.get("/api/executions?run=retry").json()["items"]
        assert [row["state"] for row in rows] == ["done", "stopped"]

    asyncio.run(verify())


def test_project_traces_through_the_workspace_socket_are_scoped_and_read_only_in_the_catalog(hub):
    from fastapi.testclient import TestClient

    from holostark.app import create_app
    from holostark.config import ConsoleConfig

    api, socket = hub
    base = "http://127.0.0.1:8097"
    cfg = {"type": "workspace", "interactive": True, "socket": str(socket)}
    config = ConsoleConfig.model_validate({"board": cfg, "microphone": {"enabled": False}})
    assert api.post("/api/projects", json={"title": "Index"}).is_success
    root = {"run": "index", "agent": "manager", "execution": "first", "seq": 0, "title": "Catalog check",
            "state": "working", "kind": "status", "text": "public progress detail"}
    child = dict(root, parent="first", execution="child", agent="worker")
    post = "/api/workspace/activity"
    calls = "/api/workspace/traces"
    batch = {"run": "index", "execution": "child", "events": [
        {"span_id": "step", "kind": "tool.start", "tool": "normalize", "ts": 10},
        {"span_id": "step", "kind": "tool.result", "outcome": "ok", "ts": 12},
    ]}
    with TestClient(create_app(native=False, console_config=config), base_url=base) as console:
        token = re.search('name="voice-token" content="([^"]+)', console.get("/").text)[1]
        headers = {"origin": base, "x-voice-token": token}
        assert console.get(post).status_code == 403
        assert console.post(post, json=root, headers={"x-voice-token": token}).status_code == 403
        assert console.post(post, json=dict(root, run="other"), headers=headers).status_code == 409
        assert console.post(post, json=dict(root, prompt="private"), headers=headers).status_code == 422
        assert console.post(post, json=root, headers=headers).is_success
        assert console.post(post, json=child, headers=headers).is_success
        assert console.post(post, json=dict(child, agent="changed"), headers=headers).status_code == 409
        assert console.post(calls, json=batch, headers=headers).json()["inserted"] == 2
        assert console.post(calls, json=batch, headers=headers).json()["inserted"] == 0
        closed = dict(child, seq=1, kind="final", state="done", text="visible only in activity")
        assert console.post(post, json=closed, headers=headers).is_success
        assert console.get(post + "/events?run=index&execution=child", headers=headers).json()["items"][0]["seq"] == 1
        trace = console.get(calls + "?run=index&execution=first", headers=headers).json()
        assert {job["agent"] for job in trace["executions"]} == {"manager", "worker"}
        assert [row["ts"] for row in trace["items"]] == [12, 10]
        assert console.get(calls + "?run=other&execution=first", headers=headers).status_code == 409
        catalog = "/api/workspace/catalog"
        rows = console.get(catalog + "?run=index", headers=headers).json()["items"]
        assert {row["agent"] for row in rows} == {"manager", "worker"}
        assert all(not row["actions"] and "id" not in row for row in rows)
        assert "public progress detail" not in json.dumps(rows)
        page = console.get(catalog + "/history?run=index&agent=worker", headers=headers).json()
        job, = page["items"]
        assert job["execution"] == "child" and job["trace"] and not page["unavailable"]
        assert "visible only in activity" not in console.get("/api/board", headers=headers).text
        assert console.post("/api/workspace/controls/worker", headers=headers,
                            json={"action": "start"}).status_code == 404

    restricted = ConsoleConfig.model_validate({"board": dict(cfg, interactive=False), "microphone": {"enabled": False}})
    with TestClient(create_app(native=False, console_config=restricted), base_url=base) as console:
        token = re.search('name="voice-token" content="([^"]+)', console.get("/").text)[1]
        headers = {"x-voice-token": token, "origin": base}
        assert console.post(post, json=root, headers=headers).status_code == 404
        assert console.get(calls + "?run=index&execution=first", headers=headers).status_code == 404
        assert not console.get(catalog + "?run=index", headers=headers).json()["items"]


def test_socket_trace_pages_fit_the_transport_without_losing_large_patch_events(hub):
    from fastapi.testclient import TestClient

    from holostark.app import create_app
    from holostark.config import ConsoleConfig

    api, socket = hub
    base = "http://127.0.0.1:8097"
    cfg = {"type": "workspace", "interactive": True, "socket": str(socket)}
    config = ConsoleConfig.model_validate({"board": cfg, "microphone": {"enabled": False}})
    assert api.post("/api/projects", json={"title": "Library"}).is_success
    scope = {"run": "library", "execution": "docs"}
    root = {**scope, "agent": "writer", "seq": 0, "title": "Update articles", "state": "working", "kind": "status"}
    assert api.post("/api/activity", json=root).is_success
    paths = ["docs/" + "т" * 220 + f"{index}.md" for index in range(24)]
    for start in range(0, 500, 100):
        batch = [{"kind": "patch.end", "span_id": f"span{i}", "outcome": "ok", "files": paths, "ts": i}
                 for i in range(start, start + 100)]
        assert api.post("/api/traces", json={**scope, "events": batch}).is_success

    with TestClient(create_app(native=False, console_config=config), base_url=base) as console:
        token = re.search('name="voice-token" content="([^"]+)', console.get("/").text)[1]
        params = {**scope, "known": 0}
        ids = []
        while True:
            result = console.get("/api/workspace/traces", params=params, headers={"x-voice-token": token})
            assert result.is_success
            assert len(result.content) <= 4 * 1024 * 1024
            page = result.json()
            assert 0 < len(page["items"]) < 500
            ids.extend(row["ts"] for row in page["items"])
            if not page["next"]:
                break
            assert len(ids) < 500
            params = {**scope, "before": page["next"]}
        assert ids == list(reversed(range(500)))
