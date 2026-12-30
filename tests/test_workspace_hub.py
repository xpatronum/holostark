"""Opt-in local end-to-end checks. Never write to the configured workspace database."""

import asyncio
import json
import os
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

    from src.holostark.hub import cli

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
            server = subprocess.Popen([sys.executable, "-B", "-m", "src.holostark.hub"])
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


def test_generated_agent_publishes_to_the_existing_workspace(hub, tmp_path, monkeypatch):
    client, socket = hub
    for key in ("RUN", "AGENT_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOLOSTARK_AGENTS_DIR", str(tmp_path / "agents"))
    command = [sys.executable, "-B", "-m", "src.holostark.hub.cli"]

    def invoke(*args):
        subprocess.run([*command, *args], check=True, timeout=8, capture_output=True)

    invoke("new", "news", "--template", "telegram", "--run", "channel")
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
    assert "mode=sample posts=2 matches=1" in card["note"]
    assert "Python release notes" not in str(board)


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
    from src.harness.mask import AgentRequest, SubagentStarted
    from src.holostark.agents import build_workers
    from src.holostark.config import ConsoleConfig
    from src.holostark.registry import build_registry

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
    from src.holostark.agents import Assignment, Job, WorkspaceRegistry
    from src.holostark.errors import ProviderError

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
