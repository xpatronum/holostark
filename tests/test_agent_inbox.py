"""A synthetic scheduler and private inbox, with no worker or external sends."""
import json
import os
import re

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from src.holostark.app import create_app
from src.holostark.config import BoardSettings, ConsoleConfig, MonitorSettings

BASE = "http://127.0.0.1:8097"
ROOT = "/api/workspace/controls"
TARGET = ROOT + "/watch"
MONITOR = {
    "type": "monitor", "run": "project", "agent": "worker", "name": "WATCH",
    "endpoint": "job-monitor", "state_field": "job", "settings_endpoint": "job-settings",
    "labels": {"scan": "Scan", "alerts": "Alerts"}, "options_field": "flags",
    "inbox": {"endpoint": "job-replies", "channels": {"team": "Team"},
              "reference_field": "case", "link_prefix": "https://example.org/item/"},
}


class Scheduler:
    def __init__(self):
        self.flags = {"scan": False, "alerts": True, "unlisted": True}
        self.row = {"id": "a1", "question": "Private text", "channel": "team", "case": 25,
                    "sender": "Example", "subject": "Demo", "received": "now", "updated": "now",
                    "status": "open", "other": "private", "link": "javascript:bad()"}
        self.state = "enabled"
        self.writes = []
        self.agent = "worker"
        self.accept = True

    def request(self, req):
        assert req.url.host == "127.0.0.1"
        if req.url.path == "/api/board":
            assert req.url.params == httpx.QueryParams(run="project")
            return httpx.Response(200, json={"run": "project", "cards": [{"agent": self.agent}],
                                            "job": self.state, "flags": self.flags})
        if req.url.path == "/api/job-replies":
            assert req.headers["x-holostar-inbox"] == "1"
            if req.method == "GET":
                return httpx.Response(200, json=[self.row])
        assert req.method == "POST" and req.headers["origin"] == BASE.replace("8097", "8787")
        self.writes.append(json.loads(req.content))
        if req.url.path == "/api/job-settings":
            row = self.writes[-1]
            self.flags[row["key"]] = row["enabled"]
            return httpx.Response(200, json=self.flags)
        assert req.url.path == "/api/job-replies"
        self.row["status"] = "queued"
        return httpx.Response(202 if self.accept else 200, json={"status": "queued"})


@pytest.fixture
def console(tmp_path, monkeypatch):
    path = tmp_path / "console.yaml"
    path.write_text(json.dumps({"board": {"type": "holostar"}, "agent_controls": {"watch": MONITOR}}))
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(path))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    app = create_app(native=False)
    scheduler = Scheduler()
    with TestClient(app, base_url=BASE) as client:
        app.state.controls.targets["watch"]._transport = httpx.MockTransport(scheduler.request)
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        yield client, {"x-voice-token": token, "origin": BASE}, scheduler


def test_private_projection_and_manual_access(console):
    client, headers, scheduler = console
    assert client.get(TARGET + "/inbox").status_code == 403
    assert client.get(ROOT + "/unknown/inbox", headers=headers).status_code == 404
    response = client.get(ROOT, headers=headers)
    assert response.json()[0]["inbox"] is True
    assert "unlisted" not in response.text and "Private text" not in response.text
    inbox = client.get(TARGET + "/inbox", headers=headers)
    assert inbox.headers["cache-control"] == "no-store"
    assert inbox.json()[0]["channel"] == "Team"
    assert inbox.json()[0]["link"] == "https://example.org/item/25"
    assert "other" not in inbox.text
    for key, value in (("channel", "other"), ("case", "../bad"), ("status", "unexpected")):
        old = scheduler.row[key]
        scheduler.row[key] = value
        response = client.get(TARGET + "/inbox", headers=headers)
        assert response.status_code == 503 and "Private text" not in response.text
        scheduler.row[key] = old
    assert not scheduler.writes


def test_edit_only_allowlisted_flags(console):
    client, headers, scheduler = console
    url = TARGET + "/settings"
    body = {"key": "scan", "enabled": True}
    for bad in ({"enabled": 1}, {"enabled": "yes"}, {"run": "elsewhere"}, {"agent": "other"}):
        assert client.post(url, headers=headers, json=body | bad).status_code == 422
    assert client.post(url, headers=headers, json=dict(body, key="unlisted")).status_code == 404
    scheduler.agent = "someone"
    assert client.post(url, headers=headers, json=body).status_code == 503
    scheduler.agent = "worker"
    result = client.post(url, headers=headers, json=body)
    assert result.json()["enabled"] == ["Scan", "Alerts"]
    assert scheduler.writes == [dict(body, agent="worker", run="project")]


def test_reply_requires_matching_open_question_and_confirmation(console):
    client, headers, scheduler = console
    url = TARGET + "/inbox"
    body = {"id": "a1", "answer": "First line\n  second line "}
    for auth in ({}, {"x-voice-token": headers["x-voice-token"]}, dict(headers, origin="https://example.org")):
        assert client.post(url, headers=auth, json=body).status_code == 403
    for bad in ({"channel": "other"}, {"answer": "   "}, {"answer": "x"*2001}, {"answer": "x\x00"}):
        assert client.post(url, headers=headers, json=body | bad).status_code == 422
    scheduler.state = "paused"
    assert client.post(url, headers=headers, json=body).status_code == 409
    scheduler.state = "running"
    assert client.post(url, headers=headers, json=dict(body, id="b")).status_code == 409
    for status in ("sent", "stale", "queued", "sending", "uncertain", "unavailable"):
        scheduler.row["status"] = status
        assert client.post(url, headers=headers, json=body).status_code == 409
    scheduler.row["status"] = "open"
    result = client.post(url, headers=headers, json=body)
    assert result.status_code == 202 and result.json() == {"status": "queued"}
    assert client.post(url, headers=headers, json=body).status_code == 409
    assert scheduler.writes == [body]


def test_ambiguous_delivery_is_never_retried(console):
    client, headers, scheduler = console
    scheduler.accept = False
    body = {"id": "a1", "answer": "Example"}
    assert client.post(TARGET + "/inbox", headers=headers, json=body).status_code == 503
    assert scheduler.writes == [body]


def test_reject_invalid_capability_config():
    for bad in ({"labels": {}}, {"settings_endpoint": "x/../../job-settings"},
                {"inbox": dict(MONITOR["inbox"], link_prefix="javascript:bad")},
                {"inbox": dict(MONITOR["inbox"], endpoint="job-monitor")}):
        with pytest.raises(ValidationError):
            MonitorSettings.model_validate(MONITOR | bad)
    with pytest.raises(ValidationError):
        ConsoleConfig.model_validate({"board": {"type": "holostar"}, "agent_controls": {
            "one": MONITOR, "two": dict(MONITOR, run="another")}})
    for bad in ({"socket": "relative"}, {"socket": "/tmp/board", "port": 9001}):
        with pytest.raises(ValidationError):
            BoardSettings(type="holostar", **bad)


@pytest.mark.skipif(os.name != "posix", reason="Unix socket required")
def test_missing_socket_fails_closed(tmp_path, monkeypatch):
    path = tmp_path / "console.yaml"
    path.write_text(json.dumps({"board": {"type": "holostar", "socket": "/nonexistent/example.sock"},
                                "agent_controls": {"watch": MONITOR}}))
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(path))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    with TestClient(create_app(native=False), base_url=BASE) as client:
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        headers = {"x-voice-token": token}
        assert client.get(ROOT, headers=headers).json()[0]["state"] == "unavailable"
        assert client.get("/api/board", headers=headers).status_code == 503


def test_interactive_workspace_is_opt_in(console):
    client, headers, _ = console
    assert not client.get("/api/status").json()["collaboration"]
    assert client.get("/api/workspace/executions", headers=headers).status_code == 404
    assert client.post("/api/workspace/projects", headers=headers, json={"title": "Example"}).status_code == 404


def test_console_history_and_posts_stay_out_of_agent_snapshot(tmp_path, monkeypatch):
    path = tmp_path / "console.yaml"
    path.write_text(json.dumps({"board": {"type": "holostar", "interactive": True}}))
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(path))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    entry = {"run": "demo", "title": "Job", "ts": 100, "state": "done", "agent": "echo"}
    writes = []

    def request(req):
        if req.method == "POST":
            writes.append((req.url.path, json.loads(req.content)))
            return httpx.Response(200, json={"id": "new"})
        if req.url.path == "/api/workspace":
            card = dict(entry, role="agent", callsign="ECHO", note="private log")
            return httpx.Response(200, json={"cards": [card], "projects": [], "events": [card],
                                             "tasks": [dict(entry, body="private task")]})
        if req.url.path == "/api/executions":
            row = dict(entry, mode="check", started_ms=100, updated_ms=120, secret="private")
            return httpx.Response(200, json={"items": [row], "next": None})
        if req.url.path == "/api/posts":
            assert req.url.params["kind"] == "report"
            return httpx.Response(200, json=[dict(entry, id="record", author="agent", text="report")])
        assert req.url.path == "/api/messages"
        return httpx.Response(200, json=[dict(entry, id="record", author="reader", text="comment")])

    app = create_app(native=False)
    with TestClient(app, base_url=BASE) as client:
        app.state.board._transport = httpx.MockTransport(request)
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        headers = {"x-voice-token": token}
        assert client.get("/api/status").json()["collaboration"]
        assert "private" not in client.get("/api/board", headers=headers).text
        frame = client.get("/api/board?timeline=true", headers=headers).json()
        assert frame["tasks"][0]["body"] == "private task"
        assert frame["events"][0]["note"] == "private log"
        assert client.get("/api/workspace/executions").status_code == 403
        runs = client.get("/api/workspace/executions?run=demo", headers=headers)
        assert runs.json()["items"][0]["agent"] == "echo" and "private" not in runs.text
        assert client.get("/api/workspace/executions?before=bad", headers=headers).status_code == 422
        url = "/api/workspace/reports?run=demo&agent="
        assert client.get(url + "other", headers=headers).status_code == 503
        assert client.get(url + "echo", headers=headers).json()["items"][0]["text"] == "report"
        assert client.get("/api/workspace/messages?run=demo", headers=headers).json()[0]["text"] == "comment"
        data = {"title": "Project"}
        assert client.post("/api/workspace/projects", headers=headers, json=data).status_code == 403
        assert client.post("/api/workspace/projects", headers=headers | {"origin": BASE}, json=data).status_code == 201
        assert writes == [("/api/projects", data)]
