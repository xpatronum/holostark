"""Exercise the actual dashboard, including its isolated CLI child process."""

import json
import os
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from holostark.app import create_app
from holostark.config import ConsoleConfig, load_config
from holostark.agents.scaffold import create

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX agent controls")
BASE = "http://127.0.0.1:8097"
CREATE = "/api/workspace/local-agents"
CONTROLS = "/api/workspace/controls"
EXAMPLE = {"name": "news", "title": "Café news", "run": "demo", "template": "telegram"}


def authorize(client):
    page = client.get("/").text
    token = re.search('name="voice-token" content="([^"]+)', page)[1]
    return {"x-voice-token": token, "origin": BASE}


@pytest.fixture
def local(tmp_path, monkeypatch):
    folder = tmp_path / "agents"
    config_path = tmp_path / "console.yaml"
    config_path.write_text("board: {type: local, agent_directory: agents}\nmicrophone: {enabled: false}\n")
    config = load_config(config_path)
    assert Path(config.board.agent_directory) == folder
    # The explicit dashboard must win over the normal voice installation.
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(tmp_path / "absent.yaml"))
    app = create_app(native=False, start_on_display=True, console_config=config)
    with TestClient(app, base_url=BASE) as client:
        yield client, authorize(client), folder


def test_empty_dashboard_creates_but_does_not_run_code(local):
    client, headers, folder = local
    status = client.get("/api/status").json()
    assert status["local_agents"] and status["board"] and status["agent_controls"]
    assert not status["collaboration"] and not status["profile"]
    assert client.get(CONTROLS, headers=headers).json() == []
    assert client.get("/api/board?timeline=true", headers=headers).json()["cards"] == []
    assert client.post(CREATE, json=EXAMPLE).status_code == 403
    assert (
        client.post(CREATE, json=EXAMPLE, headers={"x-voice-token": headers["x-voice-token"]}).status_code
        == 403
    )
    assert client.post(CREATE, json=EXAMPLE, headers=headers | {"origin": "http://other"}).status_code == 403
    for extra in ({"code": "pass"}, {"command": ["echo"]}, {"template": "shell"}, {"name": "../x"}):
        assert client.post(CREATE, json=EXAMPLE | extra, headers=headers).status_code == 422
    assert not folder.exists()
    created = client.post(CREATE, json=EXAMPLE, headers=headers)
    assert created.status_code == 201
    assert created.json()["state"] == "enabled"
    assert str(folder) not in created.text
    assert sorted(p.name for p in (folder / "news").iterdir()) == [
        "agent.json",
        "agent.py",
        "bot.token",
        "channels.json",
    ]
    assert (folder / "news/bot.token").stat().st_mode & 0o077 == 0
    assert (folder / "news/bot.token").read_bytes() == b""
    duplicate = client.post(CREATE, json=EXAMPLE, headers=headers)
    assert duplicate.status_code == 409
    assert "already in use" in duplicate.json()["error"]
    assert client.post(CREATE, json=EXAMPLE | {"name": "other"}, headers=headers).status_code == 409
    assert not (folder / "other").exists()
    card = client.get("/api/board?timeline=true", headers=headers).json()["cards"][0]
    assert card["state"] == "queued" and card["agent"] == "news"


def test_pause_resume_and_one_pass_run_use_the_same_files(local, monkeypatch):
    client, headers, folder = local
    monkeypatch.setenv("PRIVATE_TEST_DATA", "not-for-agents")
    assert client.post(CREATE, json=EXAMPLE, headers=headers).is_success
    spec = client.app.state.controls.local_agents["news"]
    entry = folder / "news/agent.py"
    entry.write_text("import os\nassert 'PRIVATE_TEST_DATA' not in os.environ\n" + entry.read_text())

    def switch(action, **extra):
        return client.post(f"{CONTROLS}/news", headers=headers, json={"action": action, **extra})

    assert switch("pause").json()["state"] == "paused"
    assert switch("start").status_code == 409
    assert switch("resume").json()["state"] == "enabled"
    assert switch("start", command=["whoami"]).status_code == 422
    assert spec.history() == []
    assert switch("start").is_success
    for _ in range(100):
        if client.get(CONTROLS, headers=headers).json()[0]["state"] == "enabled":
            break
        time.sleep(0.04)
    assert spec.history()[0]["state"] == "done"
    screen = client.get("/api/board?timeline=true", headers=headers).json()
    assert len(screen["cards"]) == 1
    assert len(screen["events"]) == 3
    assert screen["cards"][0]["note"] == spec.history()[0]["note"]
    assert "mode=sample posts=2 matches=1" in screen["cards"][0]["note"]
    assert "note" not in client.get("/api/board", headers=headers).json()["cards"][0]
    assert client.get("/api/board?timeline=true").status_code == 403
    assert switch("stop").status_code == 409
    assert switch("pause").json()["state"] == "paused"
    assert spec.paused


def test_open_dashboard_discovers_cli_agents_without_importing_them(local):
    client, headers, folder = local
    spec = create(folder, "new", "sales", "New", "basic")
    (spec.directory / "agent.py").write_text("raise RuntimeError('must not import')")
    for _ in range(2):
        controls = client.get(CONTROLS, headers=headers).json()
        assert len(controls) == 1 and controls[0]["state"] == "enabled"
    response = client.get("/api/board?timeline=true", headers=headers).json()
    assert response["cards"][0]["run"] == "sales"
    assert not spec.history()


def test_yaml_board_only_runs_the_bound_file_and_keeps_settings_private(local):
    client, headers, folder = local
    folder.mkdir()
    manifest = folder / "queue.yaml"
    (folder / "rules.md").write_text("private instruction")
    manifest.write_text(
        "entrypoint: queue.py:check\nsettings: {label: private-value}\ninstructions_file: rules.md\n"
    )
    (folder / "queue.py").write_text(
        "def check(ctx):\n"
        "    assert ctx.settings['label'] == 'private-value'\n"
        "    assert ctx.instructions == 'private instruction'\n"
        "    return 'public result'\n"
    )
    (row,) = client.get(CONTROLS, headers=headers).json()
    assert row["agent"] == "queue" and row["state"] == "enabled"
    board = client.get("/api/board?timeline=true", headers=headers).json()
    assert board["cards"][0]["state"] == "queued"

    def switch(action, **extra):
        return client.post(f"{CONTROLS}/queue", headers=headers, json={"action": action, **extra})

    assert switch("start", config="other.yaml").status_code == 422
    assert switch("pause").json()["state"] == "paused"
    assert switch("start").status_code == 409
    assert switch("resume").json()["state"] == "enabled"
    assert switch("start").is_success
    for _ in range(100):
        if client.get(CONTROLS, headers=headers).json()[0]["state"] == "enabled":
            break
        time.sleep(0.04)
    board = client.get("/api/board?timeline=true", headers=headers)
    assert board.json()["cards"][0]["note"] == "public result"
    assert "private-value" not in board.text and str(folder) not in board.text
    assert "private instruction" not in board.text and "rules.md" not in board.text
    manifest.write_text(manifest.read_text().replace("private-value", "other"))
    assert client.get(CONTROLS, headers=headers).json()[0]["state"] == "unavailable"
    assert switch("start").status_code == 409
    manifest.write_text("settings: [")
    (folder / "other.yaml").write_text("entrypoint: queue.py:check\n")
    controls = client.get(CONTROLS, headers=headers).json()
    assert {row["agent"]: row["state"] for row in controls} == {"queue": "unavailable", "other": "enabled"}


def test_failed_agent_cannot_break_an_unrelated_card(local):
    client, headers, folder = local
    for name in ("broken", "healthy"):
        assert client.post(CREATE, json=EXAMPLE | {"name": name, "title": name}, headers=headers).is_success
    (folder / "broken/.history.json").write_text("private malformed data")
    result = client.get("/api/board?timeline=true", headers=headers)
    assert "malformed" not in result.text
    assert [card["state"] for card in result.json()["cards"]] == ["blocked", "queued"]


def test_local_creation_is_separate_from_workspace_publication(tmp_path):
    spec = create(tmp_path, "poll", "run", "Poll", "basic")
    with pytest.raises(ValueError):
        ConsoleConfig.model_validate({"board": {"type": "holostar", "agent_directory": "x"}})
    socket = tmp_path / "test/api.sock"
    board = {
        "type": "workspace",
        "interactive": True,
        "agent_directory": str(tmp_path),
        "socket": str(socket),
    }
    config = ConsoleConfig.model_validate({"board": board, "microphone": {"enabled": False}})
    with TestClient(create_app(native=False, console_config=config), base_url=BASE) as client:
        headers = authorize(client)
        assert not client.get("/api/status").json()["local_agents"]
        assert client.post(CREATE, json=EXAMPLE, headers=headers).status_code == 404
        assert client.get(CONTROLS, headers=headers).json()[0]["agent"] == "poll"
        assert client.post(f"{CONTROLS}/poll", headers=headers, json={"action": "start"}).is_success
        for _ in range(100):
            if client.get(CONTROLS, headers=headers).json()[0]["state"] == "enabled":
                break
            time.sleep(0.04)
        assert spec.history()[0]["state"] == "done"
        events = [json.loads(p.read_text()) for p in sorted((socket.parent / "events").glob("*.json"))]
        assert [e["state"] for e in events] == ["working", "working", "done"]


def test_cannot_shadow_an_existing_process_or_register_a_second_control(tmp_path):
    create(tmp_path, "poll", "run", "Poll", "basic")
    config = ConsoleConfig.model_validate(
        {
            "board": {"type": "local", "agent_directory": str(tmp_path)},
            "agent_controls": {
                "existing": {
                    "type": "process",
                    "run": "run",
                    "agent": "poll",
                    "name": "Other",
                    "command": ["echo"],
                }
            },
        }
    )
    with (
        pytest.raises(ValueError, match="Duplicate local agent control"),
        TestClient(create_app(native=False, console_config=config), base_url=BASE),
    ):
        pass


def test_board_model_agent_sends_only_role_and_task_to_local_fixture(local):
    """Use a real isolated CLI child and loopback HTTP. Never contact an external provider."""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    client, headers, folder = local
    received = []

    class Completion(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'data: {"choices":[{"delta":{"content":"private answer"}}]}\n\ndata: [DONE]\n\n')

    with HTTPServer(("127.0.0.1", 0), Completion) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            folder.mkdir()
            (folder / "role.md").write_text("private instruction")
            (folder / "review.yaml").write_text(
                "harness: {type: direct}\nllm:\n  type: openai_compatible\n"
                f"  base_url: http://127.0.0.1:{server.server_port}/v1\n  model: fixture\n"
                "instructions_file: ./role.md\ntask: private task\ntimeout: 5\n"
            )
            assert client.get(CONTROLS, headers=headers).json()[0]["agent"] == "review"
            assert not received
            assert client.post(f"{CONTROLS}/review", json={"action": "start"}, headers=headers).is_success
            for _ in range(160):
                state = client.get(CONTROLS, headers=headers).json()[0]["state"]
                if state == "enabled":
                    break
                time.sleep(0.05)
            assert state == "enabled"
        finally:
            server.shutdown()
            thread.join(timeout=2)

    (path, body), = received
    assert path == "/v1/chat/completions" and body["model"] == "fixture"
    assert body["messages"] == [
        {"role": "system", "content": "private instruction"},
        {"role": "user", "content": "private task"},
    ]
    assert (folder / ".review.result.txt").read_text() == "private answer\n"
    board = client.get("/api/board?timeline=true", headers=headers)
    assert ".review.result.txt" in board.json()["cards"][0]["note"]
    assert all(value not in board.text for value in ("private answer", "private task", "private instruction"))
