"""Exercise the actual dashboard, including its isolated CLI child process."""

import json
import os
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.holostark.app import create_app
from src.holostark.config import ConsoleConfig, load_config
from src.holostark.sdk.catalog import create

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
