"""Public trace metadata is opt-in, immutable and scoped to one execution tree."""
import asyncio
import re
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_workspace_activity import (
    BASE,
    EVENT,
    USAGE,
    database_test,
    temporary_workspace,
)

from src.holostark.app import create_app
from src.holostark.errors import Conflict
from src.holostark.workspace import (
    ActivityEvent,
    NewTask,
    ProjectName,
    TraceBatch,
    WorkspaceReader,
)

PATH = "/api/workspace/traces"
START = {"kind": "tool.start", "span_id": "call", "ts": 100, "tool": "functions.exec_command", "label": "Check"}
RESULT = {"kind": "tool.result", "span_id": "call", "ts": 120, "outcome": "ok", "duration_ms": 20, "exit_code": 0}
LINK = {"kind": "agent.link", "span_id": "spawn", "ts": 99, "relation": "spawn", "target": "worker"}
PATCH = {"kind": "patch.end", "span_id": "edit", "ts": 110, "outcome": "ok", "files": ["src/app.py"], "hidden_files": 2}
MODEL = {"kind": "model.usage", "span_id": "reply", "ts": 121, "usage": USAGE, "model": "small"}
COMPACT = {"kind": "context.compacted", "span_id": "compact", "ts": 130}
BATCH = {"run": "catalog", "execution": "one", "events": [RESULT, START, LINK, PATCH, MODEL, COMPACT]}


def test_only_public_metadata_is_accepted():
    for path in ("/tmp/file", "../file", "src/../file", "~/project", "a//b", r"C:\dir\file", "C:/file",
                 "src/.env", "foo/.git/conf", "keys/master", "private/dir", "src/client.pem", "secret.json",
                 "secrets.txt", "foo/credentials.yaml", "src/tokens.txt", "id_rsa", "sk-12345678.py", "a" * 301):
        with pytest.raises(ValidationError):
            TraceBatch(**dict(BATCH, events=[dict(PATCH, files=[path])]))
    for event in (
        dict(START, arguments="raw"), dict(START, tool="bad tool"), dict(START, label="a" * 161),
        dict(START, label="Mail test@example.invalid"), dict(RESULT, label="Contact @example"),
        dict(START, span_id="sk-" + "x" * 10), dict(LINK, target="ghp_" + "x" * 20),
        dict(START, ts=True), dict(START, label="two\nlines"), dict(RESULT, output="raw"),
        dict(START, label='{"cmd": "pwd"}'), dict(RESULT, label="Bearer placeholder"),
        dict(MODEL, model="api_key=example"), dict(START, label="Read /tmp/file"),
        dict(RESULT, outcome="assumed"), dict(RESULT, duration_ms=-1), dict(RESULT, exit_code=1.5),
        dict(LINK, target="bad/path"), dict(LINK, relation="reply"), dict(PATCH, files=["file"] * 25),
        dict(PATCH, hidden_files=-1), dict(PATCH, outcome="received"), dict(MODEL, model="a" * 101),
        dict(MODEL, usage=dict(USAGE, prompt="hidden")), dict(MODEL, usage=dict(USAGE, cached_input_tokens=99)),
        dict(COMPACT, text="hidden"), dict(COMPACT, kind="reasoning"), dict(COMPACT, span_id="/"),
    ):
        with pytest.raises(ValidationError):
            TraceBatch(**dict(BATCH, events=[event]))
    for fields in ({"seq": 1}, {"parent": "root"}):
        with pytest.raises(ValidationError):
            ActivityEvent(**dict(EVENT, task_id="task", **fields))


def test_trace_protocol(monkeypatch, tmp_path):
    pytest.importorskip("rethinkdb")
    from src.holostark.rethink import RethinkWorkspace

    config = tmp_path / "console.yaml"
    config.write_text("board: {type: rethinkdb}\n")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(config))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    monkeypatch.delenv("HOLOSTARK_PLUGINS", raising=False)
    monkeypatch.setattr(RethinkWorkspace, "_watch", AsyncMock())
    record = AsyncMock(return_value={"run": "catalog", "execution": "one", "accepted": 6, "inserted": 6})
    history = AsyncMock(return_value={"trace_id": "one", "executions": [EVENT], "items": [], "next": None})
    monkeypatch.setattr(RethinkWorkspace, "record_trace", record)
    monkeypatch.setattr(RethinkWorkspace, "traces", history)
    with TestClient(create_app(native=False), base_url=BASE) as client:
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        headers = {"x-voice-token": token}
        url = PATH + "?run=catalog&execution=one"
        assert client.get(url).status_code == 403
        assert client.post(PATH, json=BATCH).status_code == 403
        assert client.get(url, headers={**headers, "origin": "http://other"}).status_code == 403
        for change in ({"events": []}, {"events": [START] * 129}, {"raw": "input"}, {"execution": "bad/"}):
            assert client.post(PATH, json={**BATCH, **change}, headers=headers).status_code == 422
        for path in (PATH, PATH + "?run=catalog", url + "&before=bad", url + "&known=-1"):
            assert client.get(path, headers=headers).status_code == 422
        assert client.post(PATH, headers=headers, json=BATCH).json() == record.return_value
        record.assert_awaited_once_with(TraceBatch(**BATCH))
        assert client.get(url, headers=headers).json() == history.return_value
        history.assert_awaited_once_with("catalog", "one", None, None)
        assert client.get(url + "&known=6", headers=headers).status_code == 200
        history.assert_awaited_with("catalog", "one", None, 6)


@database_test
def test_trace_tree_task_binding_and_idempotent_backfill():
    async def run():
        async with temporary_workspace() as store:
            catalog = (await store.project(ProjectName(title="Catalog")))["id"]
            other = (await store.project(ProjectName(title="Other")))["id"]
            task = await store.task(NewTask(run=catalog, title="Search", body="Hidden task"))

            def send(**fields):
                return store.record_activity(ActivityEvent(**{"ts": 1, **EVENT, "run": catalog, **fields}))

            data = TraceBatch(**dict(BATCH, run=catalog, execution="worker"))
            with pytest.raises(Conflict):
                await store.record_trace(data)
            with pytest.raises(Conflict):
                await send(task_id=task["id"], run=other)
            with pytest.raises(Conflict):
                await send(task_id="unknown")
            await send(task_id=task["id"])
            await send(execution="sub", parent="one")
            worker = await send(execution="worker", parent="sub", kind="final", state="done", usage=USAGE)
            root = await send(seq=1, kind="final", state="done", text="Done")
            assert root["task_id"] == task["id"] and "task_id" not in worker
            await send(run=other)
            await send(run=other, execution="worker", parent="one")
            await send(execution="unrelated")
            assert not (await store.traces(catalog, "worker"))["items"]
            results = await asyncio.gather(store.record_trace(data), store.record_trace(data))
            assert all(row["accepted"] == 6 and row["execution"] == "worker" for row in results)
            assert sum(row["inserted"] for row in results) == 6
            duplicate = TraceBatch(run=catalog, execution="worker", events=[START, START])
            assert (await store.record_trace(duplicate))["inserted"] == 0
            with pytest.raises(Conflict):
                await store.record_trace(TraceBatch(run=catalog, execution="worker", events=[dict(START, ts=91)]))

            snapshot = await store.page()
            assert snapshot["supports_traces"]
            assert "functions.exec_command" not in str(snapshot)
            assert "functions.exec_command" not in (await WorkspaceReader(store).snapshot()).model_dump_json()
            assert (await store.activity(run=catalog, execution="worker"))["items"] == [worker]
            assert (await store.activity(run=catalog, execution="one"))["items"] == [root]
            trace = await store.traces(catalog, "worker")
            assert trace == await store.traces(catalog, "one")
            assert trace["task_id"] == task["id"] and trace["trace_id"] == "one"
            assert [row["execution"] for row in trace["executions"]] == ["one", "sub", "worker"]
            assert [row["ts"] for row in trace["items"]] == [130, 121, 120, 110, 100, 99]
            assert all(row["trace_id"] == "one" and row["execution"] == "worker" for row in trace["items"])
            assert "Hidden task" not in str(trace) and "pending" not in str(trace)
            assert (await store.traces(other, "one"))["items"] == []
            assert (await store.traces(catalog, "unrelated"))["items"] == []
            assert (await store.record_trace(data.model_copy(update={"run": other})))["inserted"] == 6
            with pytest.raises(Conflict):
                await store.traces(other, "sub")
            # A half-published status is private to the activity writer, even
            # if it occurs on an ancestor or the execution being inspected.
            async with store._connection() as conn:
                await store.log.runs.get_all(root["id"], worker["id"]).update(
                    {"pending": {"text": "Hidden pending update"}}
                ).run(conn)
            assert trace == await store.traces(catalog, "worker")
            assert trace == await store.traces(catalog, "one")

    asyncio.run(run())


@database_test
def test_trace_pages_include_all_siblings_and_preserve_board_revision():
    from src.holostark.rethink import r

    async def run():
        async with temporary_workspace() as store:
            # Await the project changefeed before measuring the effect of trace writes.
            # store.project() also invalidates locally, so its first signal can be early.
            catalog = "catalog"
            changed = store.board_changed
            async with await store._connect() as conn:
                project = {"id": catalog, "title": "Catalog", "chats": [{"run": catalog, "title": "General"}]}
                await r.table("projects").insert(project).run(conn)
            await asyncio.wait_for(changed.wait(), 4)

            await store.record_activity(ActivityEvent(**dict(EVENT, run=catalog)))
            for start in range(0, 52, 4):
                siblings = [ActivityEvent(**dict(EVENT, run=catalog, execution=str(i), parent="one",
                                                  state="done", kind="final", ts=i)) for i in range(start, start + 4)]
                await asyncio.gather(*(store.record_activity(event) for event in siblings))
            snapshot = await store.page()
            for i in range(4):
                events = [dict(COMPACT, span_id=f"s{i}-{j}") for j in range(128)]
                await store.record_trace(TraceBatch(run=catalog, execution=str(i), events=events))
            first = await store.traces(catalog, "0")
            assert len(first["executions"]) == 53 and first["task_id"] is None
            assert len(first["items"]) == 500 and first["next"]
            tail = await store.traces(catalog, "one", first["next"])
            assert len(tail["items"]) == 12 and tail["next"] is None
            ids = [row["id"] for row in first["items"] + tail["items"]]
            assert ids == sorted(set(ids), reverse=True)
            unchanged = await store.traces(catalog, "one", known=512)
            assert unchanged["total"] == 512 and unchanged["items"] == [] and not unchanged["next"]
            assert unchanged["executions"] == first["executions"]
            newest = await store.traces(catalog, "one", known=510)
            assert newest["total"] == 512 and newest["items"] == first["items"][:2]
            assert (await store.traces(catalog, "one", newest["next"]))["items"][0] == first["items"][2]
            assert snapshot == await store.page()
            assert store.board_revision == snapshot["board_revision"] and store.revision == snapshot["revision"]

    asyncio.run(run())
