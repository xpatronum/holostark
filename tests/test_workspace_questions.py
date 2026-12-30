"""Questions are versioned native tasks. Only the dashboard answers them."""
import asyncio
import os
import re
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from src.holostark.app import create_app
from src.holostark.config import RethinkSettings
from src.holostark.errors import Conflict
from src.holostark.workspace import (
    AnswerQuestion,
    Message,
    MoveTask,
    NewQuestion,
    NewTask,
    ProjectName,
    WorkspaceReader,
)

BASE = "http://127.0.0.1:8097"
ASK = "/api/workspace/questions"
ANSWER = ASK + "/answer"
QUESTION = {
    "run": "catalog", "agent": "editor", "key": "export-format",
    "title": "Формат", "body": "Экспортировать все строки?",
}
REPLY = {"run": "catalog", "id": "q-123", "revision": 1, "answer": "Да"}


def test_question_protocol(monkeypatch, tmp_path):
    pytest.importorskip("rethinkdb")
    from src.holostark.rethink import RethinkWorkspace

    config = tmp_path / "console.yaml"
    config.write_text("board: {type: rethinkdb}\n")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(config))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    monkeypatch.delenv("HOLOSTARK_PLUGINS", raising=False)
    monkeypatch.setattr(RethinkWorkspace, "_watch", AsyncMock())
    ask = AsyncMock(return_value={"state": "blocked"})
    reply = AsyncMock(return_value={"state": "working"})
    monkeypatch.setattr(RethinkWorkspace, "question", ask)
    monkeypatch.setattr(RethinkWorkspace, "answer", reply)
    with TestClient(create_app(native=False), base_url=BASE) as client:
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        local = {"x-voice-token": token}
        dashboard = {**local, "origin": BASE}
        assert client.post(ASK, json=QUESTION).status_code == 403
        assert client.post(ANSWER, json=REPLY, headers={"origin": BASE}).status_code == 403
        for headers in (local, {**local, "origin": "http://localhost:8097"}, {**local, "origin": "https://foreign"}):
            assert client.post(ANSWER, json=REPLY, headers=headers).status_code == 403
        for path, data in [
            (ASK, dict(QUESTION, key="a/b")), (ASK, dict(QUESTION, title="t" * 141)),
            (ASK, dict(QUESTION, body="b" * 1601)), (ASK, dict(QUESTION, answer="Да")),
            (ANSWER, dict(REPLY, answer=" ")), (ANSWER, dict(REPLY, answer="a" * 1601)),
            (ANSWER, dict(REPLY, revision=0)), (ANSWER, dict(REPLY, state="done")),
        ]:
            assert client.post(path, headers=dashboard, json=data).status_code == 422
        assert client.post(ASK, json=QUESTION, headers=local).status_code == 201
        assert client.post(ANSWER, json=REPLY, headers=dashboard).status_code == 200
        ask.assert_awaited_once_with(NewQuestion(**QUESTION))
        reply.assert_awaited_once_with(AnswerQuestion(**REPLY))


@pytest.mark.skipif(not os.getenv("HOLOSTARK_TEST_RETHINKDB_PORT"), reason="Requires a test RethinkDB server")
def test_questions_atomic_delivery_and_isolation():
    from src.holostark.rethink import RethinkWorkspace, r

    async def run():
        database = "test_questions_" + uuid4().hex
        cfg = RethinkSettings(type="rethinkdb", port=int(os.environ["HOLOSTARK_TEST_RETHINKDB_PORT"]), database=database)
        store = RethinkWorkspace(cfg)
        try:
            async with store.lifetime():
                await asyncio.wait_for(store.changed.wait(), 15)
                catalog = (await store.project(ProjectName(title="Catalog")))["id"]
                other = (await store.project(ProjectName(title="Other")))["id"]
                question = NewQuestion(**dict(QUESTION, run=catalog))
                a, b = await asyncio.gather(store.question(question), store.question(question))
                assert a == b and a["state"] == "blocked" and a["revision"] == 1
                assert a["question_key"] == question.key and "answer" not in a
                assert len((await store.page())["events"]) == 1
                separate = await store.question(question.model_copy(update={"run": other}))
                assert separate["id"] != a["id"]
                for change in ({"body": "Other?"}, {"title": "Changed"}, {"agent": "Else"}, {"run": "missing"}):
                    with pytest.raises(Conflict):
                        await store.question(question.model_copy(update=change))
                await store.post(Message(run=catalog, agent="editor", text="Yes"))
                assert await store.question(question) == a
                normal = await store.task(NewTask(run=catalog, title="Normal"))
                answer = AnswerQuestion(run=catalog, id=a["id"], revision=1, answer="Private reply")
                for change in ({"id": normal["id"]}, {"id": "missing"}, {"run": other}, {"revision": 2}):
                    with pytest.raises(Conflict):
                        await store.answer(answer.model_copy(update=change))
                for state in ("working", "queued", "blocked"):
                    with pytest.raises(Conflict):
                        await store.move(MoveTask(id=a["id"], run=catalog, revision=1, state=state))
                results = await asyncio.gather(store.answer(answer), store.answer(answer), return_exceptions=True)
                assert sum(isinstance(x, Conflict) for x in results) == 1
                current = await store.question(question)
                assert current["state"] == "working" and current["revision"] == 2 and current["answer"] == answer.answer
                with pytest.raises(Conflict):
                    await store.answer(answer.model_copy(update={"revision": 2}))
                closed = await store.move(MoveTask(id=a["id"], run=catalog, revision=2, state="done"))
                assert await store.question(question) == closed
                assert closed["revision"] == 3 and closed["answer"] == answer.answer
                for state in ("working", "blocked", "stopped"):
                    with pytest.raises(Conflict):
                        await store.move(MoveTask(id=a["id"], run=catalog, revision=3, state=state))
                await store.move(MoveTask(id=separate["id"], run=other, revision=1, state="stopped"))
                with pytest.raises(Conflict):
                    await store.answer(answer.model_copy(update={"run": other, "id": separate["id"], "revision": 2}))
                page = await store.page()
                assert len(page["tasks"]) == 3 and len(page["events"]) == 6
                assert answer.answer not in str(page["events"])
                assert answer.answer not in (await WorkspaceReader(store).snapshot()).model_dump_json()
        finally:
            async with await r.connect(host="127.0.0.1", port=cfg.port) as conn:
                if database in await r.db_list().run(conn):
                    await r.db_drop(database).run(conn)

    asyncio.run(run())
