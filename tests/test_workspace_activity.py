"""Public execution logs remain separate from the assistant's board projection."""
import asyncio
import os
import re
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from src.holostark.app import create_app
from src.holostark.config import RethinkSettings
from src.holostark.errors import Conflict
from src.holostark.rethink_activity import ActivityIndex
from src.holostark.workspace import ActivityEvent, ProjectName, WorkspaceReader

BASE = "http://127.0.0.1:8097"
PATH = "/api/workspace/activity"
EVENTS = PATH + "/events"
EVENT = {"run": "catalog", "agent": "worker", "execution": "one", "title": "Search",
         "state": "working", "kind": "status", "seq": 0}
USAGE = {"input_tokens": 32, "cached_input_tokens": 20, "output_tokens": 7, "reasoning_output_tokens": 3}
database_test = pytest.mark.skipif(not os.getenv("HOLOSTARK_TEST_RETHINKDB_PORT"), reason="Requires RethinkDB")


def test_activity_index_distinguishes_unmeasured_and_zero():
    view = ActivityIndex()
    initial = dict(EVENT, id="a", ts=10)
    view.apply({"new_val": initial})
    before = view.snapshot()
    reserved = dict(initial, pending={"text": "hidden"})
    assert not view.apply({"old_val": initial, "new_val": reserved})
    assert view.snapshot() == before
    result = dict(initial, seq=1, usage={"input_tokens": 0, "output_tokens": 0}, state="done")
    view.apply({"old_val": reserved, "new_val": result})
    assert before["usage"][0]["measured"] == 0
    assert view.snapshot()["usage"][0]["measured"] == 1
    assert "cached_input_tokens" not in view.snapshot()["usage"][0]
    assert view.snapshot()["activity"] == [result]
    restored = ActivityIndex()
    restored.apply({"new_val": dict(result, pending={"text": "hidden"})})
    assert restored.snapshot() == view.snapshot()


def test_zero_token_runs_preserve_known_splits_until_a_positive_count_has_no_breakdown():
    view = ActivityIndex()
    empty = dict(EVENT, id="a", ts=10, usage={"input_tokens": 0, "output_tokens": 0})
    model = dict(EVENT, id="b", ts=11, execution="two", usage=USAGE)
    view.apply({"new_val": empty})
    view.apply({"new_val": model})
    assert view.snapshot()["usage"][0]["cached_input_tokens"] == 20
    unknown = dict(empty, seq=1, usage={"input_tokens": 5, "output_tokens": 0})
    view.apply({"old_val": empty, "new_val": unknown})
    report = view.snapshot()["usage"][0]
    assert "cached_input_tokens" not in report and report["reasoning_output_tokens"] == 3
    measured = dict(unknown, seq=2, usage={**unknown["usage"], "cached_input_tokens": 2})
    view.apply({"old_val": unknown, "new_val": measured})
    assert view.snapshot()["usage"][0]["cached_input_tokens"] == 22


def test_activity_protocol(monkeypatch, tmp_path):
    pytest.importorskip("rethinkdb")
    from src.holostark.rethink import RethinkWorkspace

    config = tmp_path / "console.yaml"
    config.write_text("board: {type: rethinkdb}\n")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(config))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    monkeypatch.delenv("HOLOSTARK_PLUGINS", raising=False)
    monkeypatch.setattr(RethinkWorkspace, "_watch", AsyncMock())
    record = AsyncMock(return_value=EVENT)
    history = AsyncMock(return_value={"items": [EVENT], "next": None})
    messages = AsyncMock(return_value={"items": [], "next": None})
    monkeypatch.setattr(RethinkWorkspace, "record_activity", record)
    monkeypatch.setattr(RethinkWorkspace, "activity", history)
    monkeypatch.setattr(RethinkWorkspace, "activity_events", messages)
    with TestClient(create_app(native=False), base_url=BASE) as client:
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        headers = {"x-voice-token": token}
        for path in (PATH, EVENTS + "?run=catalog&execution=one"):
            assert client.get(path).status_code == 403
            assert client.get(path, headers={**headers, "origin": "http://other"}).status_code == 403
        assert client.post(PATH, json=EVENT).status_code == 403
        for change in (
            {"run": "bad/"}, {"execution": ""}, {"parent": "../"}, {"title": "x" * 141}, {"text": "x" * 8001},
            {"seq": -1}, {"seq": 1.5}, {"seq": 2**53}, {"ts": True}, {"kind": "reasoning"}, {"prompt": "private"},
            {"usage": {}}, {"usage": dict(USAGE, cached_input_tokens=33)}, {"usage": dict(USAGE, output_tokens=2)},
            {"usage": dict(USAGE, input_tokens="32")}, {"usage": dict(USAGE, total_tokens=39)},
        ):
            assert client.post(PATH, json={**EVENT, **change}, headers=headers).status_code == 422
        for path in (PATH + "?before=invalid", PATH + "?execution=one", EVENTS,
                     EVENTS + "?run=catalog&execution=one&before=-1"):
            assert client.get(path, headers=headers).status_code == 422
        assert client.post(PATH, json=EVENT, headers=headers).json() == EVENT
        record.assert_awaited_once_with(ActivityEvent(**EVENT))
        assert client.get(PATH + "?run=catalog&execution=one", headers=headers).json()["items"] == [EVENT]
        history.assert_awaited_once_with("catalog", None, None, None, "one")
        assert client.get(EVENTS + "?run=catalog&execution=one&before=2", headers=headers).json()["items"] == []
        messages.assert_awaited_once_with("catalog", "one", "2", steps=False)


@asynccontextmanager
async def temporary_workspace():
    from src.holostark.rethink import RethinkWorkspace, r

    database = "test_activity_" + uuid4().hex
    cfg = RethinkSettings(type="rethinkdb", port=int(os.environ["HOLOSTARK_TEST_RETHINKDB_PORT"]), database=database)
    store = RethinkWorkspace(cfg)
    try:
        async with store.lifetime():
            await asyncio.wait_for(store.changed.wait(), 15)
            yield store
    finally:
        async with await r.connect(host="127.0.0.1", port=cfg.port) as conn:
            if database in await r.db_list().run(conn):
                await r.db_drop(database).run(conn)


@database_test
def test_activity_delivery_usage_and_privacy():
    async def run():
        async with temporary_workspace() as store:
            catalog = (await store.project(ProjectName(title="Catalog")))["id"]
            other = (await store.project(ProjectName(title="Other")))["id"]
            page = await store.page()
            assert page["activity"] == page["usage"] == []

            def send(**fields):
                return store.record_activity(ActivityEvent(**dict(EVENT, run=catalog, **fields)))

            with pytest.raises(Conflict):
                await store.record_activity(ActivityEvent(**EVENT))
            with pytest.raises(Conflict):
                await send(parent="one")
            a, b = await asyncio.gather(send(text="Running"), send(text="Running"))
            assert a == b and a["ts"] == a["started_ms"]
            assert a["preview"] == "Running"
            for change in ({"text": "different"}, {"seq": 1, "title": "changed"}, {"seq": 2, "agent": "other"},
                           {"seq": 2, "parent": "missing"}):
                with pytest.raises(Conflict):
                    await send(**change)
            with pytest.raises(Conflict):
                await store.record_activity(ActivityEvent(**dict(EVENT, run=other, execution="two", parent="one")))
            await send(seq=4, model="test", kind="progress", text="Public progress", usage=USAGE)
            for change in ({"seq": 1}, {"seq": 5, "usage": dict(USAGE, cached_input_tokens=19)}):
                with pytest.raises(Conflict):
                    await send(**change)
            entry = await send(seq=5, state="done", kind="final", text="Public final")
            with pytest.raises(Conflict):
                await send(seq=6, usage=USAGE)
            assert entry["model"] == "test" and entry["usage"] == USAGE
            assert (await send(text="Running")) == entry
            assert (await store.page())["activity"] == [entry]
            child = await send(execution="two", parent="one")
            concurrent = await send(execution="three", parent="one", usage=USAGE)
            page = await store.page()
            assert {row["execution"] for row in page["activity"]} == {"two", "three"}
            assert page["usage"] == [dict(run=catalog, agent="worker", executions=3, measured=2,
                                          **{key: value * 2 for key, value in USAGE.items()})]
            assert "Public" not in str(page)
            assert "Search" not in (await WorkspaceReader(store).snapshot()).model_dump_json()
            assert len((await store.activity())["items"]) == 3
            assert (await store.activity(execution="one", run=catalog))["items"] == [entry]
            assert (await store.activity(execution="one", run=other))["items"] == []
            assert (await store.activity(run=catalog, parent="one", agent="worker"))["items"] == [concurrent, child]
            assert (await store.activity(run=other))["items"] == []
            messages = await store.activity_events(catalog, "one")
            assert [e["text"] for e in messages["items"]] == ["Public final", "Public progress", "Running"]
            assert (await store.activity_events(other, "one"))["items"] == []

    asyncio.run(run())


@database_test
def test_activity_pages_races_and_changefeed_recovery(monkeypatch):
    from src.holostark.rethink import RethinkWorkspace
    from src.holostark.rethink_activity import ActivityLog

    async def run():
        async with temporary_workspace() as store:
            catalog = (await store.project(ProjectName(title="Catalog")))["id"]

            def event(**fields):
                return ActivityEvent(**{**EVENT, "run": catalog, "ts": 1000, **fields})

            first = await store.record_activity(event())
            assert first["ts"] == 1000
            attempts = await asyncio.gather(*(
                store.record_activity(event(seq=1, text=f"Attempt {i}")) for i in range(5)
            ), return_exceptions=True)
            assert sum(isinstance(x, Conflict) for x in attempts) == 4
            # All records use identical timestamps. Cursors must carry a tie-breaker.
            for i in range(2, 53):
                await store.record_activity(event(seq=i, kind="progress", usage=dict(USAGE, input_tokens=i + 32)))
                await store.record_activity(event(execution=str(i), parent="one", state="done", kind="final"))
            messages = await store.activity_events(catalog, "one")
            assert len(messages["items"]) == 50 and messages["next"]
            tail = await store.activity_events(catalog, "one", before=messages["next"])
            assert tail["next"] is None
            assert [v["seq"] for v in messages["items"] + tail["items"]] == list(range(52, -1, -1))
            for filters in ({}, {"parent": "one"}, {"run": catalog, "agent": "worker"}):
                page = await store.activity(**filters)
                assert len(page["items"]) == 50 and page["next"]
                tail = await store.activity(**filters, before=page["next"])
                assert tail["next"] is None
                keys = [v["id"] for v in page["items"] + tail["items"]]
                assert keys == sorted(set(keys), reverse=True)
                assert len(keys) == (51 if "parent" in filters else 52)
            prev = await store.page()
            assert prev["usage"] == [dict(run=catalog, agent="worker", executions=52, measured=1,
                                          **dict(USAGE, input_tokens=84))]
            # Interrupt one write between the durable reservation and the archive insert.
            final = event(seq=53, kind="final", text="Finished", state="done", ts=1001)
            with monkeypatch.context() as patch:
                patch.setattr(ActivityLog, "_publish", AsyncMock(side_effect=RuntimeError("crash")))
                with pytest.raises(RuntimeError, match="crash"):
                    await store.record_activity(final)
            assert "Finished" not in str(await store.activity())
            other = RethinkWorkspace(store.settings)
            async with other.lifetime():
                await asyncio.wait_for(other.changed.wait(), 15)
                snapshot = await other.page()
                assert snapshot["usage"] == prev["usage"]
                assert [v["seq"] for v in snapshot["activity"]] == [53]
                assert (await other.record_activity(final))["state"] == "done"
                assert (await other.activity_events(catalog, "one"))["items"][0]["text"] == "Finished"
                async with asyncio.timeout(5):
                    while prev["activity"] != snapshot["activity"]:
                        prev = await store.page(prev["revision"])
                assert prev["usage"] == snapshot["usage"]

    asyncio.run(run())


@database_test
def test_token_samples_neither_wake_discussion_nor_hide_visible_steps():
    from src.holostark.rethink import r

    async def run():
        async with temporary_workspace() as store:
            # Use an external writer to wait for the real, squashed project change
            # without a second wakeup from local write-through invalidation.
            catalog = "search"
            changed = store.board_changed
            async with await store._connect() as conn:
                project = {"id": catalog, "title": "Search", "chats": [{"run": catalog, "title": "General"}]}
                await r.table("projects").insert(project).run(conn)
            await asyncio.wait_for(changed.wait(), 4)

            async def post(seq, **fields):
                await store.record_activity(ActivityEvent(**{**EVENT, "run": catalog, "seq": seq, **fields}))

            await post(0, text="Reading")
            await post(1, text=None, usage=USAGE)
            base = await store.page()
            await post(2, text="Results", kind="progress")
            await post(3, text=None, state="done", kind="final")
            page = await store.page(base["revision"])
            assert page["board_revision"] == base["board_revision"]
            steps = await store.activity_events(catalog, "one", steps=True)
            assert [row["seq"] for row in steps["items"]] == [3, 2, 0]
            assert len((await store.activity_events(catalog, "one"))["items"]) == 4
            await store.project(ProjectName(title="Another project"))
            updated = await store.page(base["board_revision"], board_only=True)
            assert len(updated["projects"]) == 2

    asyncio.run(run())


def test_native_analytics_match_project_roster_and_exclude_answers():
    from src.holostark.analytics import BoardAnalytics

    page = {
        "projects": [{"id": name, "title": name, "chats": [{"run": name, "title": "Main"}]} for name in ("catalog", "search")],
        "activity": [dict(EVENT, ts=1, title="Private", preview="Private"), dict(EVENT, agent="child", ts=2, state="done")],
        "cards": [{"run": "catalog", "agent": "worker", "state": "blocked"}],
        "tasks": [{"run": "catalog", "question_key": "decision", "answer": "Private"},
                  {"run": "catalog", "state": "done", "title": "Private", "ts": 2}],
        "usage": [dict(USAGE, run="catalog", executions=2, measured=1), dict(USAGE, run="search", executions=1, measured=1)],
    }
    report = BoardAnalytics.native_report(page, "catalog")
    assert report["tasks"] == {"done": 1}
    assert report["agents"] == {"working": 1, "done": 1}
    assert report["usage"] == {"executions": 2, "measured": 1, "input_tokens": 32, "output_tokens": 7}
    assert BoardAnalytics.native_report(page)["usage"]["input_tokens"] == 64
    assert "Private" not in repr(report)


@database_test
def test_parallel_consoles_and_cancelled_start_create_one_schema(monkeypatch, tmp_path):
    from contextlib import AsyncExitStack

    from src.holostark.rethink import RethinkWorkspace, r

    monkeypatch.setenv("HOME", str(tmp_path))

    async def open_consoles():
        config = RethinkSettings(type="rethinkdb", port=int(os.environ["HOLOSTARK_TEST_RETHINKDB_PORT"]),
                                 database="test_startup_" + uuid4().hex)
        consoles = [RethinkWorkspace(config) for _ in range(5)]
        started, finish = asyncio.Event(), asyncio.Event()
        original = consoles[0]._ensure_schema

        async def hold_first(conn):
            started.set()
            await finish.wait()
            await original(conn)

        monkeypatch.setattr(consoles[0], "_ensure_schema", hold_first)
        try:
            async with asyncio.timeout(16), AsyncExitStack() as stack:
                first = consoles[0].lifetime()
                await first.__aenter__()
                await started.wait()
                closing = asyncio.create_task(first.__aexit__(None, None, None))
                for store in consoles[1:]:
                    await stack.enter_async_context(store.lifetime())
                finish.set()
                await closing
                await asyncio.gather(*(s.changed.wait() for s in consoles[1:] if not s.ready))
                assert all(s.ready for s in consoles[1:])
                async with await consoles[1]._connect() as conn:
                    configs = r.db("rethinkdb").table("table_config").filter({"db": config.database})
                    tables = await configs["name"].coerce_to("array").run(conn)
                    assert sorted(tables) == [
                        "activity_events", "agent_runs", "agents", "messages", "projects", "tasks", "trace_events"
                    ]
        finally:
            finish.set()
            async with await r.connect(host="127.0.0.1", port=config.port) as conn:
                if config.database in await r.db_list().run(conn):
                    await r.db_drop(config.database).run(conn)

    asyncio.run(open_consoles())
