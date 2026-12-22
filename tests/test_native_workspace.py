"""Console protocol plus opt-in tests against a disposable, empty RethinkDB database."""
import asyncio
import os
import re
from uuid import uuid4
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from src.holostark.app import create_app
from src.holostark.board import BoardQuery, TaskDraft
from src.holostark.config import RethinkSettings, load_config
from src.holostark.errors import Conflict, ProviderError
from src.holostark.workspace import WorkspaceBacklog, WorkspaceReader

BASE = "http://127.0.0.1:8097"


@pytest.fixture
def configured(monkeypatch, tmp_path):
    path = tmp_path / "console.yaml"
    path.write_text("board: {type: rethinkdb, backlog: true}\n")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(path))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    monkeypatch.delenv("HOLOSTARK_PLUGINS", raising=False)
    return path


def test_local_driver_config(configured):
    assert load_config().board == RethinkSettings(type="rethinkdb", port=28015, database="holostark", backlog=True)
    for item in ("port: 0", "database: test/other", "host: remote", "backlog: 'false'"):
        configured.write_text("board: {type: rethinkdb, " + item + "}")
        with pytest.raises(ValueError):
            load_config()


def test_no_board_disables_both_views_and_writes(configured):
    with TestClient(create_app(native=False, display_factory=None), base_url=BASE) as client:
        status = client.get("/api/status").json()
        assert not any(status[k] for k in ("native_workspace", "board", "backlog"))
        assert "Карта агентов" not in client.get("/").text
        assert client.get("/api/workspace").status_code == 404


def test_board_capabilities_are_separate():
    store = AsyncMock()
    store.page.return_value = {
        "projects": [{"id": "p", "title": "Project", "chats": [{"run": "r", "title": "Main"}]}],
        "cards": [{"run": "r", "title": "Review", "ts": 1, "state": "working", "callsign": "A", "role": "QA",
                   "note": "private-note"}],
        "tasks": [{"run": "r", "title": "Task", "state": "working", "ts": 2, "body": "private-body"}],
        "events": [{"note": "private-history"}],
    }
    reader = WorkspaceReader(store)
    view = asyncio.run(reader.snapshot())
    assert view.inspect(BoardQuery(view="overview"))["tasks_by_state"] == {"working": 1}
    assert "private" not in view.model_dump_json()
    assert not hasattr(reader, "enqueue") and not hasattr(reader, "post")
    draft = TaskDraft(run="r", text="Long\n" + "q" * 160)
    asyncio.run(WorkspaceBacklog(store).enqueue(draft))
    task, = store.task.await_args.args
    assert task.body == draft.text and len(task.title) == 140 and not task.agent


def test_native_endpoints_protect_reads_writes_and_errors(configured, monkeypatch):
    pytest.importorskip("rethinkdb")
    from src.holostark.rethink import RethinkWorkspace

    pending = AsyncMock(return_value=None)
    monkeypatch.setattr(RethinkWorkspace, "page", pending)
    monkeypatch.setattr(RethinkWorkspace, "_watch", AsyncMock())
    monkeypatch.setattr(RethinkWorkspace, "channel", AsyncMock(side_effect=Conflict("Already exists")))
    monkeypatch.setattr(RethinkWorkspace, "messages", AsyncMock(side_effect=ProviderError("Unavailable")))
    server = create_app(native=False)
    with TestClient(server, base_url=BASE) as client:
        index = client.get("/").text
        assert "Карта агентов" in index and "<iframe" not in index
        assert 'aria-label="HoloStar"' not in index and "Рабочая область" in index
        assert index.count('class="brand"') == 1
        for file in ("holostar.css", "holostar.js", "orbit.js"):
            assert client.get("/assets/" + file).status_code == 200
        token = re.search('name="voice-token" content="([^"]+)', index)[1]
        headers = {"x-voice-token": token}
        info = client.get("/api/status").json()
        assert info["native_workspace"] and info["backlog"]
        assert server.state.providers.create("harness").board is server.state.board
        assert client.get("/api/workspace").status_code == 403
        assert client.get("/api/workspace/messages?run=main").status_code == 403
        assert client.post("/api/workspace/tasks", json={}).status_code == 403
        assert client.get("/api/workspace", headers={**headers, "origin":"http://foreign"}).status_code == 403
        assert client.get("/api/workspace?after=abc", headers=headers).status_code == 204
        pending.assert_awaited_once_with("abc")
        assert client.get("/api/workspace/messages?run=r", headers=headers).status_code == 503
        assert client.post("/api/workspace/channels", headers=headers,
                           json={"title":"Main","project":"p"}).status_code == 409
        for path, data in (
            ("messages", {"run": "r", "text": " "}),
            ("agents", {"run": "r", "agent": "a", "state": "working", "title": "Task", "shell": "x"}),
            ("tasks", {"run": "r/bad", "title": "Task"}),
            ("tasks/move", {"run":"r", "id":"a", "state":"bad", "revision":1}),
        ):
            assert client.post("/api/workspace/" + path, headers=headers, json=data).status_code == 422


@pytest.mark.skipif(not os.getenv("HOLOSTARK_TEST_RETHINKDB_PORT"), reason="Requires a test RethinkDB server")
def test_native_board_changefeed_and_atomic_edits():
    from src.holostark.rethink import RethinkWorkspace, r
    from src.holostark.workspace import AgentUpdate, ChannelName, Message, MoveTask, NewTask, ProjectName

    async def run():
        database = "test_holostark_" + uuid4().hex
        cfg = RethinkSettings(type="rethinkdb", port=int(os.environ["HOLOSTARK_TEST_RETHINKDB_PORT"]), database=database)
        store = RethinkWorkspace(cfg)
        try:
            async with store.lifetime():
                await asyncio.wait_for(store.changed.wait(), 15)
                project = await store.project(ProjectName(title="Release"))
                main = project["id"]
                name = ChannelName(project=main, title="Review")
                channel = (await store.channel(name))["run"]
                with pytest.raises(Conflict):
                    await store.channel(name)
                with pytest.raises(Conflict):
                    await store.task(NewTask(run="missing", title="test"))
                task = await store.task(NewTask(run=channel, title="Review", body="Confidential text"))
                edit = MoveTask(id=task["id"], run=channel, revision=1, state="working")
                with pytest.raises(Conflict):
                    await store.move(edit.model_copy(update={"run":main}))
                result = await asyncio.gather(store.move(edit), store.move(edit), return_exceptions=True)
                assert sum(isinstance(x, Conflict) for x in result) == 1
                await store.update(AgentUpdate(run=main, agent="A", state="done", title="Test", note="private"))
                await store.post(Message(run=channel, text="Hi", agent="A"))
                assert await store.messages(main) == []
                assert (await store.messages(channel))[0]["text"] == "Hi"
                snapshot = await store.page()
                assert len(snapshot["events"]) == 3
                assert snapshot["tasks"][0]["state"] == "working"
                assert "Confidential" not in (await WorkspaceReader(store).snapshot()).model_dump_json()
                # A second writer bypassing this process must wake the shared feed.
                async with await r.connect(host="127.0.0.1", port=cfg.port, db=database) as conn:
                    await r.table("projects").get(main).update({"title":"Changed"}).run(conn)
                async with asyncio.timeout(6):
                    while snapshot["projects"][0]["title"] != "Changed":
                        snapshot = await store.page(snapshot["revision"])
            assert not store.ready
        finally:
            async with await r.connect(host="127.0.0.1", port=cfg.port) as conn:
                if database in await r.db_list().run(conn):
                    await r.db_drop(database).run(conn)

    asyncio.run(run())
