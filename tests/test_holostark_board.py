"""Offline checks for the embedded HoloStar board."""

import asyncio
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from src.holostark import board


@pytest.fixture
def client():
    app = FastAPI()
    board.install_board(app)
    with TestClient(app) as client:
        yield client


def test_assets_are_scoped(client):
    page = client.get("/board/")
    assert page.status_code == 200 and 'src="./board.js"' in page.text
    for name in ("board.js", "art.js", "board.css", "mark.svg"):
        asset = client.get("/board/" + name)
        assert asset.status_code == 200
        if name == "board.js":
            assert "fetch('./api/board?" in asset.text
    assert client.get("/board/store.py").status_code == 404
    assert client.get("/board/.env").status_code == 404


def test_fixed_local_destination(client, monkeypatch):
    snapshot = {"store": "RethinkDB", "selected": "all"}
    upstream = AsyncMock(return_value=httpx.Response(
        200, json=snapshot, request=httpx.Request("GET", board.DASHBOARD)))
    monkeypatch.setattr(httpx.AsyncClient, "get", upstream)
    path = "/board/api/board"
    assert client.get(path + "?project=http://example.org").status_code == 422
    assert client.get(path, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get(path + "?project=all&url=elsewhere").json() == snapshot
    upstream.assert_awaited_once_with(board.DASHBOARD, params={"project": "all"})


@pytest.mark.parametrize("error", [httpx.ReadTimeout("private"), ValueError("private"), TimeoutError()])
def test_unavailable(client, monkeypatch, error):
    monkeypatch.setattr(httpx.AsyncClient, "get", AsyncMock(side_effect=error))
    response = client.get("/board/api/board")
    assert response.status_code == 503
    assert "private" not in response.text and "HoloStar" in response.text


def test_milestone_is_opt_in(monkeypatch):
    process = Mock(returncode=0, wait=AsyncMock(return_value=0))
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    assert not asyncio.run(board.publish_stage("verify"))
    monkeypatch.setenv("CODEX_THREAD_ID", "thread")
    assert not asyncio.run(board.publish_stage("secret prompt"))
    spawn.assert_not_called()
    assert asyncio.run(board.publish_stage("verify"))
    assert spawn.call_args.args == (str(board.Path.home() / ".local/bin/holostar"), "verify")
    assert set(spawn.call_args.kwargs["env"]) == {"CODEX_THREAD_ID", "HOME"}


def test_milestone_timeout_reaps_process(monkeypatch):
    process = Mock(returncode=None, wait=AsyncMock(side_effect=[TimeoutError(), -9]))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    monkeypatch.setenv("CODEX_THREAD_ID", "thread")
    assert not asyncio.run(board.publish_stage("verify"))
    process.kill.assert_called_once()
    assert process.wait.await_count == 2


def test_project_history_only_merged_with_compatibility_symlink(tmp_path, monkeypatch):
    pytest.importorskip("rethinkdb")
    from tools.holostar import store
    project, legacy = tmp_path / "holostark", tmp_path / "previous"
    project.mkdir()
    monkeypatch.setenv("HOLOSTAR_PROJECT_ALIAS", str(legacy))
    new, old = map(store.collector.project_key, (str(project), str(legacy)))
    frame = dict(default=new, projects={old: "previous", new: "holostark"},
                 main=[{"project": old}], runs=[{"project": new}, {"project": "other"}])
    store.preserve_project_history(frame, project)
    assert frame["default"] == new
    try:
        legacy.symlink_to(project, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("This Windows account cannot create directory symlinks")
        raise
    store.preserve_project_history(frame, project)
    assert frame["default"] == old and frame["projects"] == {old: "holostark"}
    assert frame["runs"] == [{"project": old}, {"project": "other"}]


@pytest.mark.parametrize("stage", [
    "inspect", "done", "blocked", "interrupted",
    "tool_started", "tool_completed", "subagent_started", "approval_required",
])
def test_ingest_voice_stage_ignores_extra_fields(tmp_path, monkeypatch, stage):
    import json
    pytest.importorskip("rethinkdb")
    from tools.holostar import store
    monkeypatch.setenv("HOLOSTAR_INBOX", str(tmp_path))
    save = Mock()
    monkeypatch.setattr(store, "save", save)
    events = board.VoiceEvents()
    events("private prompt")
    assert not list(tmp_path.iterdir())
    events(stage)
    item, = tmp_path.glob("*.json")
    payload = json.loads(item.read_text())
    assert set(payload) == {"id", "at", "source", "event", "thread"}
    payload.update(prompt="secret", project="untrusted", role="main", tool="secret",
                   arguments={"secret": True}, result="secret")
    item.write_text(json.dumps(payload))
    store.drain(None, dict(default="correct", main=[], runs=[]), tmp_path)
    row = save.call_args.args[2]
    assert row["source"] == "voice" and row["event"] == stage
    assert row["role"] == "HoloStark" and row["project"] == "correct"
    assert "secret" not in str(row) and not item.exists()
