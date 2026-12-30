"""Read and command boundaries for the console's agent catalog."""

import asyncio
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from src.holostark.app import create_app
from src.holostark.config import ConsoleConfig, load_config
from src.holostark.controls import AgentControls
from src.holostark.sdk import load_agent
from src.holostark.sdk.catalog import create

BASE = "http://127.0.0.1:8097"
CATALOG = "/api/workspace/catalog"
CONTROLS = "/api/workspace/controls"
POSIX = pytest.mark.skipif(os.name != "posix", reason="Local SDK agents need POSIX")
DATABASE = pytest.mark.skipif(not os.getenv("HOLOSTARK_TEST_RETHINKDB_PORT"), reason="Requires RethinkDB")


@contextmanager
def console(config):
    with TestClient(create_app(native=False, console_config=config), base_url=BASE) as client:
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        yield client, {"x-voice-token": token, "origin": BASE}


def settings(board, **options):
    return ConsoleConfig.model_validate({"microphone": {"enabled": False}, "board": board, **options})


def local(root):
    return settings({"type": "local", "agent_directory": str(root)})


@POSIX
def test_runtime_resume_only_releases_the_pause(tmp_path):
    spec = create(tmp_path, "poll", "run", "Poll", "basic")

    async def verify():
        runtime = AgentControls(local(tmp_path))
        try:
            assert (await runtime.stop("poll"))["state"] == "paused"
            assert spec.paused
            assert (await runtime.resume("poll"))["state"] == "enabled"
            assert not spec.paused
            assert spec.history() == []
            assert runtime.targets["poll"].process.child is None
        finally:
            await runtime.close()

    asyncio.run(verify())


@POSIX
def test_local_card_uses_the_action_contract_and_never_imports_during_discovery(tmp_path):
    with console(local(tmp_path)) as (client, headers):
        assert client.get(CATALOG).status_code == 403
        assert client.get(CATALOG, headers=headers).json()["items"] == []
        spec = create(tmp_path, "poll", "run", "News", "basic")
        marker = tmp_path / "imported"
        (spec.directory / "agent.py").write_text(f"open({str(marker)!r},'w').close()")
        response = client.get(CATALOG, headers=headers)
        assert response.headers["cache-control"] == "no-store"
        assert str(tmp_path) not in response.text
        (item,) = response.json()["items"]
        assert (item["run"], item["agent"], item["name"]) == ("run", "poll", "News")
        assert item["sources"] == ["local"]
        assert item["actions"] == ["start", "pause"]
        assert client.get(CATALOG, params={"run": "other"}, headers=headers).json()["items"] == []
        url = f"{CONTROLS}/{item['id']}"
        assert client.post(url, headers=headers, json={"action": "pause"}).json()["actions"] == ["resume"]
        assert client.post(url, headers=headers, json={"action": "start"}).status_code == 409
        assert client.post(url, headers=headers, json={"action": "resume"}).json()["actions"] == [
            "start",
            "pause",
        ]
        assert not marker.exists()


def test_board_reports_cannot_claim_control_by_display_name_or_key():
    config = settings(
        {"type": "holostar"},
        agent_controls={
            "approved": {
                "type": "process",
                "run": "one",
                "agent": "poll",
                "name": "News",
                "command": [sys.executable, "-c", "print('private command')"],
            }
        },
    )
    base = {
        "run": "one",
        "agent": "poll",
        "callsign": "News",
        "title": "Check",
        "role": "Worker",
        "state": "done",
        "ts": 3,
        "note": "private note",
        "id": "approved",
        "actions": ["start"],
    }
    data = {
        "projects": [],
        "tasks": [],
        "cards": [base, dict(base, run="two"), dict(base, agent="approved"), dict(base, agent=None)],
    }
    with console(config) as (client, headers):
        client.app.state.board._transport = httpx.MockTransport(lambda req: httpx.Response(200, json=data))
        response = client.get(CATALOG, headers=headers)
        assert response.status_code == 200
        assert "private" not in response.text
        items = {(item["run"], item["agent"]): item for item in response.json()["items"]}
        assert len(items) == 3
        target = items.pop(("one", "poll"))
        assert target["actions"] == ["start"] and target["id"] == "approved"
        assert target["report"]["state"] == "done" and target["state"] == "stopped"
        for item in items.values():
            assert item["type"] == "observer" and item["actions"] == [] and "id" not in item
        assert client.post(CONTROLS + "/poll", json={"action": "start"}, headers=headers).status_code == 404
        assert client.app.state.controls.targets["approved"].child is None


@POSIX
def test_disconnected_workspace_keeps_local_reports_available(tmp_path):
    spec = create(tmp_path, "poll", "run", "News", "basic")
    load_agent(spec).run()
    config = settings(
        {
            "type": "workspace",
            "interactive": True,
            "socket": str(tmp_path / "offline.sock"),
            "agent_directory": str(tmp_path),
        }
    )
    with console(config) as (client, headers):
        data = client.get(CATALOG, headers=headers).json()
        assert data["unavailable"] == ["workspace"]
        (item,) = data["items"]
        assert item["report"]["note"] == "Hello from poll"
        assert item["actions"] == ["start", "pause"]
        assert client.get("/api/board", headers=headers).status_code == 503

        def unexpected_request(request):
            pytest.fail(f"Overview polled the disconnected source: {request.url.path}")

        client.app.state.board._transport = httpx.MockTransport(unexpected_request)
        assert client.get(CONTROLS).status_code == 403
        (control,) = client.get(CONTROLS, headers=headers).json()
        assert control["report"] == item["report"]
        assert control["actions"] == item["actions"]


def test_catalog_is_off_without_a_board():
    with console(settings(None)) as (client, headers):
        assert client.get(CATALOG, headers=headers).status_code == 404


def wait_for(client, url, headers, match):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = client.get(url, headers=headers)
        if response.status_code == 200 and match(response.json()):
            return response.json()
        time.sleep(0.06)
    pytest.fail(f"{url} did not reach the expected state")


@POSIX
@DATABASE
def test_rethink_directory_merges_card_and_parallel_executions_by_channel(tmp_path):
    from rethinkdb import RethinkDB

    port = int(os.environ["HOLOSTARK_TEST_RETHINKDB_PORT"])
    name = "test_catalog_" + uuid4().hex
    config_path = tmp_path / "console.yaml"
    config_path.write_text(
        json.dumps(
            {
                "board": {"type": "rethinkdb", "port": port, "database": name, "agent_directory": "agents"},
                "microphone": {"enabled": False},
            }
        )
    )
    config = load_config(config_path)
    assert config.board.agent_directory == str(tmp_path / "agents")
    db = RethinkDB()
    with db.connect(host="127.0.0.1", port=port, timeout=4) as conn:
        db.db_create(name).run(conn)
        try:
            with console(config) as (client, headers):
                path = "/api/workspace"
                wait_for(client, path, headers, lambda _: True)
                p = client.post(path + "/projects", json={"title": "First"}, headers=headers).json()
                channel = p["chats"][0]["run"]
                event = {"run": channel, "agent": "poll", "title": "Report", "state": "working"}
                assert client.post(path + "/agents", json=event, headers=headers).is_success
                for execution in ("one", "two"):
                    body = dict(event, execution=execution, kind="status", seq=0, text="Last public step")
                    assert client.post(path + "/activity", json=body, headers=headers).is_success
                wait_for(client, CATALOG, headers, lambda d: len(d["items"]) == 1)
            spec = create(tmp_path / "agents", "poll", channel, "News", "basic")
            with console(config) as (client, headers):
                batch = wait_for(client, CATALOG, headers, lambda d: not d["unavailable"])
                (row,) = batch["items"]
                assert row["name"] == "News"
                assert set(row["sources"]) == {"local", "rethinkdb"}
                assert {job["execution"] for job in row["executions"]} == {"one", "two"}
                assert row["actions"] == ["start", "pause"]
                assert "report" not in client.get(CONTROLS, headers=headers).json()[0]
                assert client.post(CONTROLS + "/poll", headers=headers, json={"action": "pause"}).is_success
                assert client.get(CATALOG, headers=headers).json()["items"][0]["actions"] == ["resume"]
                assert not list((tmp_path / "agents").glob("*/.history.json"))
                spec.resume()
                load_agent(spec).run()
                (control,) = client.get(CONTROLS, headers=headers).json()
                assert control["report"]["note"] == "Hello from poll"
                assert control["report"] == client.get(CATALOG, headers=headers).json()["items"][0]["report"]
                assert (
                    client.post(
                        path + "/local-agents",
                        headers=headers,
                        json={"run": channel, "name": "new", "title": "New", "template": "basic"},
                    ).status_code
                    == 404
                )
        finally:
            db.db_drop(name).run(conn)


@POSIX
def test_history_groups_progress_by_pass_and_respects_channel_and_auth(tmp_path):
    spec = create(tmp_path, "poll", "run", "News", "basic")
    worker = load_agent(spec)
    for _ in range(2):
        worker.run()
    with console(local(tmp_path)) as (client, headers):
        path = CATALOG + "/history?run=run&agent=poll"
        assert client.get(path).status_code == 403
        assert client.get(path, headers=headers | {"origin": "http://other"}).status_code == 403
        data = client.get(path, headers=headers).json()
        first, second = data["items"]
        assert first["execution"] != second["execution"]
        assert first["started_ms"] >= second["started_ms"]
        assert all(row["state"] == "done" and row["note"] == "Hello from poll" for row in data["items"])
        assert all(row["sources"] == ["local"] for row in data["items"])
        for params in ({"run": "run", "agent": "unknown"}, {"run": "other", "agent": "poll"}):
            assert not client.get(CATALOG + "/history", params=params, headers=headers).json()["items"]
        assert client.get(CATALOG + "/history?agent=poll", headers=headers).status_code == 422


@POSIX
def test_legacy_sdk_journal_does_not_invent_passes_and_a_crash_is_not_left_running(tmp_path):
    spec = create(tmp_path, "poll", "run", "News", "basic")
    journal = spec.directory / ".history.json"
    journal.write_text(
        json.dumps(
            {"run": "run", "agent": "poll", "events": [{"state": "done", "note": "old result", "ts": 2}]}
        )
    )
    with console(local(tmp_path)) as (client, headers):
        path = CATALOG + "/history?run=run&agent=poll"
        assert client.get(path, headers=headers).json()["items"] == []
        worker = load_agent(spec)
        worker.run()
        assert spec.history()[-1]["note"] == "old result"
        data = json.loads(journal.read_text())
        data["runs"][0]["state"] = "working"
        journal.write_text(json.dumps(data))
        (entry,) = client.get(path, headers=headers).json()["items"]
        assert entry["state"] == "stopped"
        data["runs"][0]["secret"] = "private content"
        journal.write_text(json.dumps(data))
        response = client.get(path, headers=headers)
        assert "private content" not in response.text
        assert response.json()["unavailable"] == ["local"]


@pytest.mark.parametrize("kind", ["workspace", "holostar"])
def test_health_sources_can_appear_without_credentials_or_actions(tmp_path, kind):
    board = {"type": kind, "interactive": True, "socket": str(tmp_path / "test.sock")}
    with console(settings(board)) as (client, headers):
        observation = {"summary": "Stable", "observed_ms": 80}
        reports = [
            {
                "run": "lab",
                "agent": "watch",
                "name": "Watcher",
                "checked_ms": 90,
                "observation": observation,
                "error": None,
            }
        ]

        def serve(request):
            assert request.method == "GET"
            if request.url.path == "/api/monitors":
                return httpx.Response(200, json=reports)
            return httpx.Response(200, json={"projects": [], "tasks": [], "cards": []})

        client.app.state.board._transport = httpx.MockTransport(serve)
        response = client.get(CATALOG + "?run=lab", headers=headers)
        (item,) = response.json()["items"]
        assert item["sources"] == ["health"]
        assert item["health"]["observation"]["summary"] == "Stable"
        assert not item["actions"] and "id" not in item
        reports[0]["run"] = "other"
        response = client.get(CATALOG + "?run=lab", headers=headers)
        assert not response.json()["items"]
        assert response.json()["unavailable"] == ["health"]
        assert "Stable" not in response.text


@POSIX
def test_directory_opt_in_keeps_the_selected_backend_and_never_promotes_read_only(tmp_path):
    root = tmp_path / "agents"
    empty = settings(None)
    assert empty.with_agents(root).board.type == "local"
    assert empty.board is None
    other = tmp_path / "other"
    for backend in [
        {"type": "local", "agent_directory": str(other)},
        {"type": "workspace", "interactive": True, "socket": str(tmp_path / "app.sock")},
        {"type": "rethinkdb", "port": 28017, "database": "custom"},
    ]:
        config = settings(backend).with_agents(root)
        assert config.board.agent_directory == str(root)
        assert config.board.model_dump(exclude={"agent_directory"}) == settings(backend).board.model_dump(
            exclude={"agent_directory"}
        )
    for denied in [{"type": "workspace"}, {"type": "holostar", "interactive": True}]:
        with pytest.raises(ValueError):
            settings(denied).with_agents(root)


@POSIX
def test_unicode_summaries_fit_the_bounded_journal(tmp_path):
    spec = create(tmp_path, "digest", "news", "Digest", "basic")
    worker = load_agent(spec)

    def long_report():
        for _ in range(16):
            worker.progress("📡" * 500)
        return "📡" * 500

    worker.check = long_report
    for _ in range(20):
        worker.run()
    events, runs = spec.journal()
    assert len(events) == len(runs) == 16
    assert {row["note"] for row in runs} == {"📡" * 500}


@POSIX
def test_changing_a_manifest_does_not_transfer_controls_or_history(tmp_path):
    spec = create(tmp_path, "digest", "news", "Digest", "basic")
    load_agent(spec).run()
    with console(local(tmp_path)) as (client, headers):
        assert client.get(CATALOG, headers=headers).json()["items"][0]["actions"] == ["start", "pause"]
        (spec.directory / "agent.json").write_text(json.dumps({"run": "other", "title": "Digest"}))
        (item,) = client.get(CATALOG, headers=headers).json()["items"]
        assert item["run"] == "news"
        assert item["state"] == "unavailable"
        assert not item["actions"]
        assert client.post(CONTROLS + "/digest", headers=headers, json={"action": "pause"}).status_code == 409
        assert not spec.paused
        response = client.get(CATALOG + "/history?run=news&agent=digest", headers=headers)
        assert not response.json()["items"]


@POSIX
def test_local_status_never_reads_history_through_a_replaced_directory(tmp_path):
    spec = create(tmp_path / "visible", "digest", "news", "Digest", "basic")
    with console(local(tmp_path / "visible")) as (client, headers):
        private = create(tmp_path / "other", "digest", "news", "Digest", "basic")
        load_agent(private).run()
        spec.directory.rename(tmp_path / "old")
        spec.directory.symlink_to(private.directory, target_is_directory=True)
        for path in (CATALOG, CATALOG + "/history?run=news&agent=digest"):
            data = client.get(path, headers=headers)
            assert data.status_code == 200
            assert "Hello from digest" not in data.text


@POSIX
@pytest.mark.parametrize("failed,available", [("activity", "sdk"), ("executions", "activity")])
def test_socket_histories_recover_independently_without_fetching_all_projects(tmp_path, failed, available):
    board = {"type": "workspace", "interactive": True, "socket": str(tmp_path / "test.sock")}
    calls = set()

    def respond(request):
        endpoint = request.url.path.rsplit("/", 1)[-1]
        calls.add(endpoint)
        if endpoint == failed or endpoint == "workspace":
            return httpx.Response(503)
        assert dict(request.url.params) == {"run": "team", "agent": "poll"}
        item = {"run": "team", "agent": "poll", "state": "done", "started_ms": 10}
        if endpoint == "executions":
            item.update(mode="sdk", execution_id="one", updated_ms=20)
        else:
            item.update(title="Latest", kind="final", seq=1, ts=20, execution="two")
        return httpx.Response(200, json={"items": [item]})

    with console(settings(board)) as (client, headers):
        client.app.state.board._transport = httpx.MockTransport(respond)
        data = client.get(CATALOG + "/history?run=team&agent=poll", headers=headers).json()
        assert [row["mode"] for row in data["items"]] == [available]
        assert data["unavailable"] == ["workspace" if failed == "executions" else "activity"]
        assert calls == {"activity", "executions"}


@POSIX
def test_only_an_unstarted_local_manifest_is_a_placeholder(tmp_path):
    create(tmp_path / "agents", "poll", "team", "Poll", "basic")
    board = {
        "type": "workspace",
        "interactive": True,
        "socket": str(tmp_path / "test.sock"),
        "agent_directory": str(tmp_path / "agents"),
    }
    card = {
        "run": "team",
        "agent": "poll",
        "callsign": "Echo",
        "role": "Agent",
        "state": "done",
        "title": "First",
        "ts": 10,
    }
    job = {
        "run": "team",
        "agent": "poll",
        "execution": "new",
        "started_ms": 20,
        "state": "queued",
        "title": "Next",
        "ts": 20,
        "kind": "status",
        "seq": 0,
    }
    data = {"projects": [], "tasks": [], "cards": [card]}

    def respond(request):
        return httpx.Response(200, json=[] if request.url.path == "/api/monitors" else data)

    with console(settings(board)) as (client, headers):
        reader = client.app.state.board
        reader._transport = httpx.MockTransport(respond)
        (item,) = client.get(CATALOG, headers=headers).json()["items"]
        assert item["report"]["title"] == "First"
        reader.invalidate()
        data["activity"] = [job]
        (item,) = client.get(CATALOG, headers=headers).json()["items"]
        assert item["report"]["state"] == "queued"
        assert item["report"]["title"] == "Next"


def test_invocation_guard_accepts_progress_and_preserves_scheduled_terminal_updates():
    from src.holostark.hub.api.schemas import Status

    event = {"run": "test", "agent": "watch", "if_invocation": "a" * 32, "note": "Checked"}
    for state in ("done", "stopped", "blocked"):
        assert Status(**event, state=state, scheduled=True).state == state
    assert Status(**event, state="working").state == "working"
    for extra in (
        {"state": "queued"},
        {"state": "working", "start_hook": "sdk"},
        {"state": "working", "scheduled": True},
        {"state": "working", "track_task": True, "title": "New"},
    ):
        with pytest.raises(ValueError):
            Status(**event, **extra)
