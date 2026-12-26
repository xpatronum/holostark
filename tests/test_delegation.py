import asyncio
import json
import re
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from src.harness.mask import IAgentHarness, StopStatus, TextDelta, TurnCompleted
from src.holostark.agents import Assignment, Followup, HarnessRuntime
from src.holostark.app import create_app
from src.holostark.config import DelegationSettings
from src.holostark.delegation import DelegationTool
from src.holostark.errors import Conflict, ProviderError

WORK = Assignment(provider="codex", title="Research", task="work")
BASE = "http://127.0.0.1:8097"


class Worker(IAgentHarness):
    def __init__(self, block=False, unknown=False):
        self.block = block
        self.unknown = unknown
        self.closed = False

    async def stream(self, request):
        self.request = request
        if self.block:
            await asyncio.Event().wait()
        yield TextDelta("result")
        yield TurnCompleted()

    async def cancel(self):
        return StopStatus.UNCONFIRMED if self.unknown else StopStatus.CANCELLED

    async def close(self):
        self.closed = True


def pool(*workers):
    policy = DelegationSettings.model_validate({"codex": {"type": "codex"}, "limit": 1})
    workers = iter(workers)
    return HarnessRuntime(policy, AsyncMock(), {"codex": lambda: next(workers)})


def test_lifecycle_and_bound():
    async def run():
        one, two, three = Worker(True), Worker(), Worker()
        runtime = pool(one, two, three)
        key = (await runtime.spawn(WORK))["id"]
        with pytest.raises(Conflict):
            await runtime.spawn(WORK)
        assert (await runtime.stop(key))["state"] == "stopped"
        assert one.closed
        await runtime.resume(key)
        await runtime.jobs[key].task
        assert two.request.messages[-1]["content"] == "work"
        await runtime.send(key, Followup(message="next"))
        await runtime.jobs[key].task
        assert [m["content"] for m in three.request.messages[1:]] == ["work", "result", "next"]
        assert (await runtime.status(key))["state"] == "done"
        assert [call.args[1] for call in runtime.registry.publish.call_args_list] == [
            "working",
            "stopped",
            "working",
            "done",
            "working",
            "done",
        ]
        assert runtime.registry.report.await_count == 2
        await runtime.close()

    asyncio.run(run())


def test_unconfirmed_stop_cannot_duplicate_remote_job():
    async def run():
        runtime = pool(Worker(True, True))
        key = (await runtime.spawn(WORK))["id"]
        assert (await runtime.stop(key))["actions"] == []
        with pytest.raises(Conflict):
            await runtime.resume(key)

    asyncio.run(run())


def test_no_worker_without_registry():
    async def run():
        runtime = pool()
        runtime.registry.publish.side_effect = ProviderError("offline")
        with pytest.raises(ProviderError):
            await runtime.spawn(WORK)
        assert not runtime.jobs

    asyncio.run(run())


def test_voice_only_controls_its_children():
    async def run():
        worker = Worker(True)
        runtime = pool(worker)
        tool = DelegationTool(runtime)
        spawn = {"arguments": {"action": "spawn", "assignment": WORK.model_dump()}}
        ok, job = await tool.run(spawn)
        assert ok["success"] and job["state"] == "running"
        assert not (await tool.run(spawn))[0]["success"]
        stop = {"arguments": {"action": "stop", "id": job["id"]}}
        assert not (await DelegationTool(runtime).run(stop))[0]["success"]
        assert (await tool.run(stop))[0]["success"]
        await runtime.close()

    asyncio.run(run())


def test_authorized_manual_controls_and_independent_voice(tmp_path, monkeypatch):
    cfg = tmp_path / "console.json"
    cfg.write_text(
        json.dumps(
            {
                "board": {"type": "workspace", "interactive": True},
                "delegation": {"codex": {"type": "codex"}},
                "microphone": {"enabled": False},
            }
        )
    )
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(cfg))
    app = create_app(native=False)
    with TestClient(app, base_url=BASE) as client:
        controller = app.state.controls
        runtime = controller.workers
        runtime.factories = {"codex": lambda: Worker(True)}
        runtime.registry = AsyncMock()
        token = re.search('name="voice-token" content="([^"]+)', client.get("/").text)[1]
        headers = {"x-voice-token": token, "origin": BASE}
        endpoint = "/api/workspace/delegations"
        assert client.post(endpoint, json=WORK.model_dump()).status_code == 403
        assert (
            client.post(endpoint, json=WORK.model_dump(), headers={"x-voice-token": token}).status_code == 403
        )
        assert (
            client.post(endpoint, json={**WORK.model_dump(), "command": "x"}, headers=headers).status_code
            == 422
        )
        created = client.post(endpoint, json=WORK.model_dump(), headers=headers)
        assert created.status_code == 201
        key = created.json()["id"]
        path = "/api/workspace/controls/" + key
        assert client.get(path, headers=headers).json()["state"] == "running"
        assert client.get(path, headers=headers).json()["actions"] == ["stop"]
        assert client.post(path, json={"action": "stop"}, headers=headers).json()["state"] == "stopped"
        assert (
            client.post(path + "/message", json={"message": "continue"}, headers=headers).json()["state"]
            == "running"
        )
        assert (
            client.post("/api/workspace/controls/foreign", json={"action": "stop"}, headers=headers).status_code
            == 404
        )
    assert runtime.jobs[key].task.done()


def test_parallel_workers_share_the_limit_and_keep_independent_state():
    async def run():
        workers = [Worker(True) for _ in range(3)]
        runtime = pool(*workers)
        runtime.policy.limit = 3
        jobs = await asyncio.gather(*(runtime.spawn(WORK) for _ in range(3)))
        assert len({job["id"] for job in jobs}) == 3
        assert all(job["state"] == "running" for job in jobs)
        with pytest.raises(Conflict):
            await runtime.spawn(WORK)
        await runtime.stop(jobs[1]["id"])
        assert [item["state"] for item in await runtime.list()] == ["running", "stopped", "running"]
        await runtime.close()
        assert all(worker.closed for worker in workers)

    asyncio.run(run())
