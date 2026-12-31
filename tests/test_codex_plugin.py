"""Offline checks for the packaged stdio plugin and its token-protected projection."""

import json
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from plugins.holostark import server as plugin
from src.holostark.app import create_app
from src.holostark.live_summary import summarize

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/holostark"
PATH = "/api/workspace/live-status/summary"
LIMITS = {"observed_ms": None, "windows": [], "stale": True}


def board():
    job = {
        "run": "demo",
        "agent": "worker",
        "title": "Run name",
        "kind": "status",
        "state": "working",
        "started_ms": 1000,
        "ts": 3000,
        "progress": {"percent": 55, "doing": "private preview"},
        "preview": "private preview",
        "suggestions": ["private idea"],
        "execution": "private ID",
        "usage": {"input_tokens": 30, "cached_input_tokens": 10, "output_tokens": 5},
    }
    return {
        "projects": [
            {"id": "p", "title": "Стенд", "chats": [{"run": "demo"}]},
            {"id": "q", "title": "Other", "chats": [{"run": "other"}]},
        ],
        "activity": [job, dict(job, run="other", state="blocked", kind="final")],
        "cards": [
            {
                "run": "demo",
                "agent": "worker",
                "state": "working",
                "note": "private note",
            }
        ],
        "tasks": [
            {
                "run": "demo",
                "agent": "worker",
                "state": "blocked",
                "question_key": "ask",
                "body": "private body",
            },
            {
                "run": "other",
                "agent": "worker",
                "state": "working",
                "question_key": "ask",
                "answer": "private answer",
            },
            {
                "run": "demo",
                "agent": "writer",
                "state": "queued",
                "title": "private title",
            },
        ],
        "usage": [
            {
                "run": "demo",
                "agent": "worker",
                "measured": 1,
                "executions": 2,
                **job["usage"],
            }
        ],
    }


def test_projection_distinguishes_executions_questions_and_partial_usage(monkeypatch):
    monkeypatch.setattr("src.holostark.live_summary.time_ns", lambda: 10_000_000_000)
    data = board()
    limits = {
        "observed_ms": 6000,
        "stale": False,
        "windows": [
            {"minutes": 300, "used_percent": 20, "resets_ms": 5000, "expired": True},
            {
                "minutes": 10080,
                "used_percent": 35,
                "resets_ms": 19000,
                "expired": False,
            },
        ],
    }
    result = summarize(data, limits)
    assert "private" not in str(result) and "Run name" not in str(result)
    assert result["working"] == result["open_tasks"] == 1
    assert result["blocked"] == 0
    assert (
        result["questions_waiting_for_user"] == result["answers_waiting_for_agent"] == 1
    )
    assert result["all_time"] == {"executions": 2, "measured": 1, "tokens": 35}
    assert [job["duration_seconds"] for job in result["jobs"]] == [9, 2]
    assert result["account_limits"]["windows"] == [
        {"minutes": 10080, "used_percent": 35, "reset_in_seconds": 9}
    ]
    scoped = summarize(data, LIMITS, project="стенд", agent="WORKER", titles=True)
    assert scoped["jobs"][0]["title"] == "Run name"
    assert scoped["jobs"][0]["percent"] == 55
    assert scoped["answers_waiting_for_agent"] == scoped["open_tasks"] == 0
    assert list(scoped["channels"]) == ["demo"]
    assert "private" not in str(scoped)
    assert "error" in summarize(data, LIMITS, project="p", run="other")
    assert "error" in summarize(data, LIMITS, agent="absent")
    assert summarize(data, LIMITS, run="other")["all_time"]["tokens"] is None
    data["usage"][0].update(input_tokens=0, output_tokens=0, cached_input_tokens=0)
    assert summarize(data, LIMITS)["all_time"]["tokens"] == 0
    data["activity"] = [
        dict(data["activity"][0], ts=i + 1000, execution=str(i)) for i in range(25)
    ]
    result = summarize(data, LIMITS)
    assert (
        result["working"] == 25
        and len(result["jobs"]) == 12
        and result["more_jobs"] == 13
    )


def test_summary_endpoint_requires_console_token_and_does_not_expose_raw_fields(
    tmp_path, monkeypatch
):
    pytest.importorskip("rethinkdb")
    from src.holostark.rethink import RethinkWorkspace

    config = tmp_path / "console.yaml"
    config.write_text(
        json.dumps(
            {"board": {"type": "rethinkdb", "live_sources": str(tmp_path / "absent")}}
        )
    )
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(config))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    monkeypatch.setattr(RethinkWorkspace, "_watch", AsyncMock())
    monkeypatch.setattr(RethinkWorkspace, "page", AsyncMock(return_value=board()))
    with TestClient(
        create_app(port=8097, native=False), base_url="http://127.0.0.1:8097"
    ) as client:
        token = re.search(r'name="voice-token" content="(.*?)"', client.get("/").text)[
            1
        ]
        headers = {"x-voice-token": token}
        assert client.get(PATH).status_code == 403
        assert (
            client.get(
                PATH, headers={**headers, "Origin": "https://example.com"}
            ).status_code
            == 403
        )
        assert client.post(PATH, headers=headers).status_code == 405
        assert (
            client.get(PATH, params={"run": "../other"}, headers=headers).status_code
            == 422
        )
        result = client.get(PATH, params={"project": "Стенд"}, headers=headers)
        assert result.status_code == 200 and result.json()["working"] == 1
        assert "private" not in result.text and "Run name" not in result.text


def test_installed_server_uses_only_two_local_get_requests(tmp_path):
    requests = []

    class Console(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            requests.append(
                (url.path, parse_qs(url.query), self.headers.get("x-voice-token"))
            )
            if self.path == "/":
                self.send_response(200)
                body = b'<meta name="voice-token" content="fake-token">'
            elif "agent=redirect" in self.path:
                self.send_response(302)
                self.send_header("Location", "/unexpected")
                body = b"private redirect"
            else:
                self.send_response(200)
                body = json.dumps(summarize(board(), LIMITS, project="p")).encode()
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    def request(method="tools/call", args=None):
        params = (
            {"name": "live_status", "arguments": args or {}}
            if method == "tools/call"
            else {}
        )
        return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}

    commands = [
        request("initialize"),
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        request("tools/list"),
        request(args={"port": 8000}),
        request(args={"titles": "true"}),
        request(args={"project": "Стенд"}),
        request(args={"agent": "redirect"}),
        request("ping"),
    ]
    install = tmp_path / "personal marketplace"
    with HTTPServer(("127.0.0.1", 0), Console) as server:
        port = str(server.server_port)
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "plugins/prepare.py"),
                "--port",
                port,
                "--output",
                str(install),
            ],
            check=True,
        )
        catalog = json.loads((install / ".agents/plugins/marketplace.json").read_text())
        folder = install / catalog["plugins"][0]["source"]["path"]
        config = json.loads((folder / "mcp.json").read_text())["mcpServers"][
            "holostark"
        ]
        assert config["type"] == "stdio" and config["args"][-1] == port
        assert (folder / "skills/live-status/SKILL.md").is_file()
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.025}
        )
        thread.start()
        try:
            process = subprocess.run(
                [sys.executable, *config["args"][config["args"].index("-I") :]],
                cwd=folder,
                text=True,
                input="\n".join(map(json.dumps, commands)) + "\n",
                capture_output=True,
                check=True,
                timeout=10,
            )
        finally:
            server.shutdown()
            thread.join()
    assert requests == [
        ("/", {}, None),
        (PATH, {"project": ["Стенд"]}, "fake-token"),
        ("/", {}, None),
        (PATH, {"agent": ["redirect"]}, "fake-token"),
    ]
    assert "fake-token" not in process.stdout and "private" not in process.stdout
    init, listing, bad_port, bad_title, status, redirect, ping = map(
        json.loads, process.stdout.splitlines()
    )
    assert init["result"]["capabilities"] == {"tools": {}}
    assert listing["result"]["tools"][0]["annotations"]["readOnlyHint"]
    assert bad_port["error"]["code"] == bad_title["error"]["code"] == -32602
    result = json.loads(status["result"]["content"][0]["text"])
    assert result["board_url"] == f"http://127.0.0.1:{port}/#board?run=demo"
    assert result["questions_url"].endswith("#board?tab=questions&run=demo")
    assert redirect["result"]["isError"]
    assert ping["result"] == {}


def test_agent_filter_and_duplicate_project_names_do_not_mix_channels():
    data = board()
    data["projects"][1]["title"] = "стенд"
    assert summarize(data, LIMITS, project="Стенд") == {"error": "ambiguous_project"}
    assert summarize(data, LIMITS, project="Стенд", run="demo")["channels"] == {
        "demo": "Стенд"
    }
    data["projects"][1]["title"] = "p"
    assert summarize(data, LIMITS, project="p")["channels"] == {"demo": "Стенд"}
    assert summarize(data, LIMITS, agent="writer")["channels"] == {"demo": "Стенд"}
    assert "other" not in str(summarize(data, LIMITS, agent="writer"))


def test_visible_services_keep_their_project_even_after_twelve_other_channels():
    data = board()
    data["projects"][:0] = [
        {"id": str(i), "title": f"Project {i}", "chats": [{"run": str(i)}]}
        for i in range(20)
    ]
    data["cards"].append({"run": "19", "agent": "Поиск", "state": "working"})
    result = summarize(data, LIMITS)
    assert result["channels"]["19"] == "Project 19" and result["channel_count"] == 22
    assert len(result["channels"]) == 12
    assert summarize(data, LIMITS, agent="поиск")["channels"] == {"19": "Project 19"}


def test_snapshot_routes_identical_questions_even_without_jobs(monkeypatch):
    page = board()
    page["projects"] = [
        {
            "id": "app",
            "title": "App",
            "chats": [{"run": "p", "title": "prod"}, {"run": "t", "title": "test"}],
        }
    ]
    page.update(activity=[], cards=[], usage=[])
    question = dict(page["tasks"][0], title="private title", question_key="private key")

    def get(port, path, token=None):
        if path == "/":
            return b'<meta name="voice-token" content="fake-token">'
        assert path == PATH and token == "fake-token"
        return json.dumps(summarize(page, LIMITS)).encode()

    monkeypatch.setattr(plugin, "get", get)
    inbox = "http://127.0.0.1:8097/#board?tab=questions"
    snapshots = []
    for run, channel, agent in [("p", "prod", "deploy"), ("t", "test", "checker")]:
        page["tasks"] = [dict(question, run=run, agent=agent)]
        snapshot = plugin.snapshot(8097, {})
        assert snapshot["questions_url"] == f"{inbox}&run={run}"
        assert snapshot["channels"][run] == "App"
        assert snapshot["question_groups"] == [
            {
                "run": run,
                "channel": channel,
                "agent": agent,
                "waiting_for_user": 1,
                "waiting_for_agent": 0,
                "questions_url": snapshot["questions_url"],
            }
        ]
        assert "private" not in str(snapshot)
        snapshots.append(snapshot)
    assert snapshots[0] != snapshots[1]

    page["tasks"].append(dict(question, run="p", agent="deploy"))
    snapshot = plugin.snapshot(8097, {})
    assert snapshot["questions_url"] == inbox
    assert {g["questions_url"] for g in snapshot["question_groups"]} == {
        inbox + "&run=p",
        inbox + "&run=t",
    }

    # Twelve visible agents in one channel can hide another pending channel.
    page["tasks"][:1] = [dict(question, run="t", agent=str(i)) for i in range(12)]
    snapshot = plugin.snapshot(8097, {})
    assert snapshot["questions_url"] == inbox
    assert snapshot["more_question_groups"] == 1
    assert snapshot["questions_waiting_for_user"] == 13


def test_question_groups_are_scoped_bounded_and_keep_pending_channels():
    data = board()
    data["projects"].extend(
        {"id": str(i), "title": f"App {i}", "chats": [{"run": str(i)}]}
        for i in range(25)
    )
    pending, answered, task = data["tasks"]
    data["tasks"] = [
        answered,
        task,
        dict(pending, state="done", run="18"),
        dict(pending, state="stopped", run="18"),
        dict(pending, run="24", agent="deploy"),
        dict(pending, run="24", agent="deploy", question_key="another"),
        dict(answered, run="24", agent="deploy"),
        dict(pending, run="24", agent="checker"),
        *(dict(pending, run=str(i)) for i in range(12)),
    ]
    result = summarize(data, LIMITS)
    assert len(result["question_groups"]) == 12
    assert result["more_question_groups"] == 3
    assert result["questions_waiting_for_user"] == 15
    assert result["answers_waiting_for_agent"] == 2
    assert all(g["waiting_for_user"] for g in result["question_groups"])
    assert all(g["run"] in result["channels"] for g in result["question_groups"])
    assert result["channels"]["24"] == "App 24"
    assert "private" not in str(result) and "another" not in str(result)
    scoped = summarize(data, LIMITS, run="24", agent="DEPLOY")
    assert scoped["more_question_groups"] == 0
    assert scoped["question_groups"] == [
        {
            "run": "24",
            "channel": "24",
            "agent": "deploy",
            "waiting_for_user": 2,
            "waiting_for_agent": 1,
        }
    ]
    assert summarize(data, LIMITS, run="18")["question_groups"] == []
