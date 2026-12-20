"""Exercise real local process transitions and an isolated simulated scheduler."""
import asyncio
import json
import re
import sys

import httpx
from fastapi.testclient import TestClient
import pytest
from pydantic import ValidationError

from src.holostark.app import create_app
from src.holostark.config import ConsoleConfig, MonitorSettings
from src.holostark.controls import HoloStarMonitor
from src.holostark.errors import ProviderError

BASE = "http://127.0.0.1:8097"
CONTROLS = "/api/workspace/controls"
TARGET = {"type": "monitor", "name": "Echo", "agent": "echo", "run": "demo", "state_field": "job",
          "endpoint": "job-monitor", "options_field": "flags", "labels": {"scan": "Scan"}}


@pytest.mark.parametrize("bad", [{"endpoint": "../edit"}, {"state_field": "a/b"}, {"agent": "a?b"}])
def test_restrict_monitor_settings(bad):
    with pytest.raises(ValidationError):
        MonitorSettings.model_validate(TARGET | bad)
    with pytest.raises(ValidationError):
        ConsoleConfig.model_validate({"board": {"type": "rethinkdb"}, "agent_controls": {"job": TARGET}})


def test_only_manual_button_can_launch_configured_command(tmp_path, monkeypatch):
    path = tmp_path / "console.yaml"
    command = [sys.executable, "-c", "import time; time.sleep(60)"]
    config = {"board": {"type": "holostar"}, "agent_controls": {"job": {
        "type": "process", "name": "Echo", "agent": "echo", "run": "demo", "command": command}}}
    path.write_text(json.dumps(config))
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(path))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    app = create_app(native=False)
    with TestClient(app, base_url=BASE) as client:
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        headers = {"x-voice-token": token, "origin": BASE}
        target = app.state.controls.targets["job"]
        assert "agent_controls" not in app.state.providers.create("harness").capabilities()
        assert client.get(CONTROLS).status_code == 403
        snapshot = client.get(CONTROLS, headers=headers)
        assert snapshot.json()[0]["state"] == "stopped" and sys.executable not in snapshot.text

        def switch(action="start", key="job", auth=headers, **extra):
            return client.post(f"{CONTROLS}/{key}", json={"action": action, **extra}, headers=auth)

        assert switch(auth={}).status_code == 403
        assert switch(auth={"x-voice-token": token}).status_code == 403
        assert switch(auth=headers | {"origin": "https://other.invalid"}).status_code == 403
        assert switch(key="other").status_code == 404
        assert switch(command=["untrusted"]).status_code == 422
        assert switch("exec").status_code == 422
        assert target.child is None
        assert switch().json()["state"] == "running"
        child = target.child
        assert switch().status_code == 409 and target.child is child
        assert switch("stop").json()["state"] == "stopped"
        assert child.returncode is not None
        assert switch().json()["state"] == "running"
        child = target.child
    assert child.returncode is not None


def test_scheduler_transitions_and_no_redirects():
    state = "running"
    writes = []

    def handle(req):
        nonlocal state
        assert req.url.host == "127.0.0.1"
        if req.method == "GET":
            assert req.url.path == "/api/board" and req.url.params["run"] == "demo"
            if state == "offline":
                return httpx.Response(302, headers={"location": "https://other.invalid"})
            return httpx.Response(200, json={"run": "demo", "job": state, "flags": {"scan": True},
                                             "cards": [{"agent": "echo", "note": "private"}]})
        assert req.url.path == "/api/job-monitor" and req.headers["origin"] == "http://127.0.0.1:8787"
        writes.append(json.loads(req.content))
        state = "stopping" if writes[-1]["action"] == "stop" else "enabled"
        return httpx.Response(200, json={"state": state})

    async def run():
        nonlocal state
        control = HoloStarMonitor(MonitorSettings(**TARGET), 8787, httpx.MockTransport(handle))
        assert await control.status() == {"state": "running", "enabled": ["Scan"]}
        await control.apply("stop")
        assert (await control.status())["state"] == "stopping"
        with pytest.raises(ProviderError):
            await control.apply("start")
        state = "paused"
        await control.apply("start")
        assert (await control.status())["state"] == "enabled"
        state = "offline"
        with pytest.raises(ProviderError):
            await control.apply("stop")
        await control.close()
        assert writes == [{"agent": "echo", "run": "demo", "action": a} for a in ("stop", "start")]

    asyncio.run(run())
