"""Monitoring exercises local adapters without launching agents, network jobs or a database."""

import asyncio
import json
import sys
import threading
from collections.abc import Iterator
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from src.holostark.hub import cli, extension, monitoring
from src.holostark.hub.api import serve
from src.holostark.hub.monitoring import (
    Finding,
    Metric,
    MonitorPolicy,
    MonitorRegistry,
    Observation,
)


@pytest.fixture
def registry() -> Iterator[MonitorRegistry]:
    sources = MonitorRegistry()
    try:
        yield sources
    finally:
        sources.close()


def source(**kwargs):
    return Mock(observe=Mock(return_value=Observation(summary="Ready", **kwargs)))


def test_slow_sources_cannot_starve_the_last_registration(registry):
    blocked = threading.Event()
    entered = threading.Event()
    lock = threading.Lock()
    count = 0

    class Slow:
        def observe(self):
            nonlocal count
            with lock:
                count += 1
                if count == 8:
                    entered.set()
            blocked.wait(2)
            return Observation(summary="Recovered")

    for index in range(8):
        registry.register("a", f"slow-{index}", "Slow", Slow())
    registry.register(
        "b", "fast", "Independent", source(), policy=MonitorPolicy(timeout_seconds=0.3)
    )

    async def exercise():
        pending = asyncio.create_task(registry.read("a"))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            [fast] = await registry.read("b")
            assert fast.error is None
        finally:
            blocked.set()
            await pending

    asyncio.run(exercise())


def test_unvalidated_copies_cannot_leak_arbitrary_metrics(registry):
    probe = source()
    bad = Metric(key="rows", label="Rows", value=1).model_copy(
        update={"value": {"text": "SECRET"}}
    )
    probe.observe.return_value = Observation(summary="Ok").model_copy(
        update={"metrics": (bad,)}
    )
    registry.register("a", "probe", "Data", probe)
    [report] = asyncio.run(registry.read())
    assert report.error == "invalid"
    assert "SECRET" not in report.model_dump_json()


def test_lightweight_extension_can_monitor_without_implementing_workspace_routes(monkeypatch):
    from types import ModuleType

    module = ModuleType("test_worker")
    probe = source()

    class TestWorker(extension.DefaultExtension):
        def register_monitors(self, registry, agents):
            registry.register("jobs", "backup", "Backups", probe)

    module.workspace_extension = TestWorker()
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setenv("HOLOSTARK_HUB_EXTENSION", module.__name__)
    extension.plugin.cache_clear()
    extension.agents.cache_clear()
    try:
        assert extension.plugin() is module.workspace_extension
        assert extension.plugin().routes(None) == []
        readers = extension.monitors()
        try:
            [report] = asyncio.run(readers.read())
            assert (report.run, report.agent) == ("jobs", "backup")
        finally:
            readers.close()
        del module.workspace_extension
        extension.plugin.cache_clear()
        assert extension.plugin() is module
    finally:
        extension.plugin.cache_clear()
        extension.agents.cache_clear()


def test_same_agent_in_two_channels_is_isolated_and_observe_never_runs_work(registry):
    left, right = source(), source()
    registry.register("a", "worker", "First", left)
    registry.register("b", "worker", "Second", right)
    left.observe.assert_not_called()
    with pytest.raises(ValueError, match="Duplicate"):
        registry.register("a", "worker", "Duplicate", right)
    with pytest.raises(ValidationError):
        registry.register("../a", "worker", "Invalid", right)
    with pytest.raises(TypeError):
        registry.register("a", "missing", "Invalid", object())

    async def exercise():
        assert await registry.read("x") == []
        assert await registry.read("a", "unknown") == []
        [report] = await registry.read(run="b")
        assert report.run == "b" and report.name == "Second"
        left.observe.assert_not_called()
        assert [row.run for row in await registry.read(agent="worker")] == ["a", "b"]

    asyncio.run(exercise())
    for probe in (left, right):
        probe.observe.assert_called_once_with()
        probe.run.assert_not_called()
        probe.resume.assert_not_called()


def test_cancelled_and_concurrent_readers_share_one_observation(registry):
    started = threading.Event()
    release = threading.Event()

    def hold():
        started.set()
        assert release.wait(5)
        return Observation(summary="Updated")

    probe = Mock(observe=Mock(side_effect=hold))
    registry.register("x", "w", "Demo", probe)

    async def exercise():
        waiting = asyncio.create_task(registry.read())
        try:
            assert await asyncio.to_thread(started.wait, 2)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            other = [asyncio.create_task(registry.read()) for _ in range(10)]
        finally:
            release.set()
        replies = await asyncio.gather(*other)
        assert all(r == replies[0] for r in replies)
        assert replies[0][0].observation.summary == "Updated"
        assert await registry.read() == replies[0]

    asyncio.run(exercise())
    probe.observe.assert_called_once_with()


def test_timeout_is_bounded_and_late_results_are_discarded(registry):
    started, release = threading.Event(), threading.Event()

    def blocked():
        started.set()
        assert release.wait(4)
        return Observation(summary="Expired")

    probe = Mock(observe=Mock(side_effect=blocked))
    policy = MonitorPolicy(cache_seconds=0.01, timeout_seconds=0.04)
    registry.register("x", "stalled", "Stalled", probe, policy=policy)
    registry.register("x", "ok", "Healthy", source())

    async def exercise():
        try:
            slow, healthy = await asyncio.wait_for(registry.read(), 1)
            assert started.is_set()
            assert slow.error == "timeout" and not slow.observation
            assert healthy.error is None
            await asyncio.sleep(0.03)
            [again] = await registry.read("x", "stalled")
            assert again.error == "timeout"
            probe.observe.assert_called_once_with()
        finally:
            release.set()
        probe.observe.side_effect = lambda: Observation(summary="New result")
        async with asyncio.timeout(2):
            while True:
                await asyncio.sleep(0.02)
                [report] = await registry.read("x", "stalled")
                if not report.error:
                    break
        assert report.observation.summary == "New result"
        assert probe.observe.call_count == 2

    asyncio.run(exercise())


def test_cache_does_not_make_old_samples_fresh(registry, monkeypatch):
    stamp = [10_000]
    monkeypatch.setattr(monitoring, "now_ms", lambda: stamp[0])
    probe = source(observed_ms=10_000)
    registry.register("x", "w", "Age", probe, policy=MonitorPolicy(max_age_seconds=10))

    async def exercise():
        [current] = await registry.read()
        assert current.error is None
        stamp[0] += 10_001
        [old] = await registry.read()
        assert old.error == "stale"
        assert old.observation.observed_ms == old.checked_ms == 10_000

    asyncio.run(exercise())
    probe.observe.assert_called_once()


def test_failure_visibility_without_exception_details(registry):
    registry.register(
        "x", "error", "Provider", Mock(observe=Mock(side_effect=RuntimeError("SECRET")))
    )
    registry.register(
        "x", "wrong", "Contract", Mock(observe=Mock(return_value={"raw": "SECRET"}))
    )
    registry.register(
        "x", "future", "Clock", source(observed_ms=monitoring.now_ms() + 3_600_000)
    )
    registry.register(
        "x",
        "ok",
        "Other",
        source(findings=[Finding(code="hold", level="owner", title="Review")]),
    )
    rows = asyncio.run(registry.read())
    assert [r.error for r in rows] == ["unavailable", "invalid", "invalid", None]
    assert "SECRET" not in str(rows)
    assert rows[-1].observation.findings[0].code == "hold"


def test_reject_unsafe_metrics_and_duplicate_findings():
    for value in (
        float("nan"),
        float("inf"),
        True,
        -(2**55),
        [],
        {"payload": "private"},
        "x" * 97,
    ):
        with pytest.raises(ValidationError):
            Metric(key="latency", label="Latency", value=value)
    metric = Metric(key="found", label="Found", value=12)
    finding = Finding(code="hold", level="warning", title="Hold")
    for items in (
        {"metrics": [metric, metric]},
        {"findings": [finding, finding]},
        {"debug": "private"},
    ):
        with pytest.raises(ValidationError):
            Observation(summary="Work", **items)
    for policy in (
        {"cache_seconds": 0},
        {"timeout_seconds": 4},
        {"max_age_seconds": -1},
    ):
        with pytest.raises(ValidationError):
            MonitorPolicy(**policy)


def test_socket_api_is_read_only_even_during_database_failure(monkeypatch):
    adapter = extension.DefaultExtension()
    probe = source(metrics=[Metric(key="size", label="Items", value=3)])

    def register(registry, agents):
        registry.register("a", "worker", "Health", probe)

    adapter.register_monitors = register
    monkeypatch.setattr(extension, "plugin", lambda: adapter)
    store = Mock(ready=False)
    app = serve.create_app(store)
    # No lifespan, database, network or outbox loop is needed for this route.
    client = TestClient(app, base_url="http://127.0.0.1")
    try:
        assert client.get("/readyz").status_code == 503
        assert client.post("/api/monitors", json={"action": "run"}).status_code == 405
        assert (
            client.get(
                "/api/monitors", headers={"origin": "http://elsewhere"}
            ).status_code
            == 403
        )
        assert client.get("/api/monitors?run=/").status_code == 422
        assert client.get("/api/monitors?run=b").json() == []
        probe.observe.assert_not_called()
        response = client.get("/api/monitors?run=a&agent=worker")
        assert response.headers["cache-control"] == "no-store"
        assert response.json()[0]["observation"]["metrics"][0]["value"] == 3
        probe.observe.assert_called_once_with()
        probe.run.assert_not_called()
        store.write.assert_not_called()
    finally:
        client.close()


def test_monitor_cli_cannot_dispatch_commands(monkeypatch, capsys):
    read = Mock(return_value=[{"agent": "worker"}])
    monkeypatch.setattr(cli, "request", read)
    monkeypatch.setattr(
        sys,
        "argv",
        ["holostark-agent", "monitors", "--agent", "worker", "--run", "demo"],
    )
    cli.main()
    read.assert_called_once_with("/api/monitors?run=demo&agent=worker")
    assert json.loads(capsys.readouterr().out) == [{"agent": "worker"}]


def test_console_requires_token_and_refuses_other_channels_or_private_payloads(
    tmp_path, monkeypatch
):
    import re

    import httpx

    from src.holostark.app import create_app

    path = tmp_path / "console.yaml"
    path.write_text(json.dumps({"board": {"type": "holostar", "interactive": True}}))
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(path))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    current = monitoring.now_ms()
    sample = Observation(
        summary="Current",
        metrics=[Metric(key="ok", label="Ready", value="yes")],
        findings=[Finding(code="pending", title="Needs review", level="owner")],
    )
    row = {
        "run": "demo",
        "agent": "reader",
        "name": "Demo",
        "observation": sample.model_dump(mode="json"),
        "checked_ms": current,
        "error": None,
    }
    answers = [
        [row],
        [dict(row, run="other")],
        [dict(row, secret="PRIVATE")],
        [row, row],
    ]

    def request(req):
        assert req.method == "GET"
        assert req.url.path == "/api/monitors"
        assert req.url.params["run"] == "demo"
        return httpx.Response(200, json=answers.pop(0))

    url = "/api/workspace/monitors?run=demo"
    app = create_app(native=False)
    with TestClient(app, base_url="http://127.0.0.1:8097") as client:
        app.state.board._transport = httpx.MockTransport(request)
        page = client.get("/").text
        token = re.search('name="voice-token" content="([^"]+)', page)[1]
        assert 'id="agentMonitors"' in page
        assert client.get("/api/status").json()["agent_monitors"] is True
        assert client.get("/assets/monitors.js").status_code == 200
        assert client.get(url).status_code == 403
        headers = {"x-voice-token": token}
        result = client.get(url, headers=headers)
        assert result.headers["cache-control"] == "no-store"
        assert result.json() == [row]
        for _ in range(3):
            rejected = client.get(url, headers=headers)
            assert rejected.status_code == 503
            assert "PRIVATE" not in rejected.text
    assert not answers
