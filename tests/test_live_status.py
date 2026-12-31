"""Live Status uses only public markers, trusted project IDs and the existing board token."""

import asyncio
import json
import os
import re
from contextlib import nullcontext
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from src.holostark.app import create_app
from src.holostark.config import RethinkSettings
from src.holostark.live_activity import Durations, markers
from src.holostark.live_status import LiveStatus
from src.holostark.rethink_activity import ActivityIndex, ActivityLog, _key, _summary
from src.holostark.rethink_journal import RethinkJournal
from src.holostark.workspace import ActivityEvent, TraceBatch

BASE = "http://127.0.0.1:8097"
PATH = "/api/workspace/live-status"


def test_live_recent_preserves_a_displaced_final_without_changing_roster_or_totals():
    view = ActivityIndex()
    a = {
        "run": "main",
        "agent": "worker",
        "id": _key("main", "a"),
        "execution": "a",
        "ts": 10,
        "seq": 0,
        "kind": "status",
        "state": "working",
    }
    b = dict(a, id=_key("main", "b"), execution="b", ts=11)
    for row in (a, b):
        view.apply({"new_val": row})
    before = view.snapshot()
    final = _summary(
        a,
        {
            "ts": 12,
            "seq": 1,
            "kind": "final",
            "state": "done",
            "text": "not a preview\nSUGGESTION: next",
        },
    )
    view.apply({"old_val": a, "new_val": final})
    assert view.snapshot()["live_recent"] == []  # Still in activity.
    progress = dict(b, ts=13, seq=1, kind="progress")
    view.apply({"old_val": b, "new_val": progress})
    after = view.snapshot()
    assert after["activity"] == [progress]
    assert after["usage"] == before["usage"]
    assert before["live_recent"] == []
    assert after["live_recent"] == [final]
    assert final["suggestions"] == ["next"] and "text" not in final

    restored = ActivityIndex()
    for row in (progress, final):
        restored.apply({"new_val": row})
    assert restored.snapshot() == {**after, "live_recent": []}


def test_only_twelve_observed_explicit_finals_are_retained():
    view = ActivityIndex()
    for i in range(15):
        row = {
            "run": "main",
            "agent": "worker",
            "id": str(i),
            "execution": str(i),
            "seq": 0,
            "ts": i,
            "state": "working",
            "kind": "status",
        }
        view.apply({"new_val": row})
        end = dict(row, state="done", kind="final" if i < 14 else "status", seq=1)
        view.apply({"old_val": row, "new_val": end})
    view.apply({"new_val": dict(row, id="next", execution="next", ts=16)})
    assert [r["id"] for r in view.snapshot()["live_recent"]] == [
        str(i) for i in range(13, 1, -1)
    ]


def test_only_opted_in_status_and_ideas_are_projected():
    start = {
        "run": "a",
        "agent": "worker",
        "execution": "job",
        "seq": 0,
        "kind": "progress",
        "state": "working",
        "ts": 100,
        "text": "not a preview\nSTATUS: 30% | Phase one\nСТАТУС: 60 % | Проверка\nURL: 80%\nSUGGESTION: no",
    }
    first = _summary({}, start)
    assert first["progress"] == {"percent": 60, "ts": 100, "doing": "Проверка"}
    assert not ({"text", "preview", "suggestions"} & first.keys())
    update = _summary(
        first,
        {
            "seq": 1,
            "ts": 300,
            "kind": "progress",
            "usage": {"input_tokens": 0, "output_tokens": 0},
        },
    )
    assert update["progress"] == first["progress"]
    later = _summary(
        update, {"seq": 2, "ts": 350, "kind": "status", "text": "Перепроверяю"}
    )
    assert later["progress"] == {"percent": 60, "ts": 100, "doing": ""}
    assert (
        later["preview"] == "Перепроверяю" and first["progress"]["doing"] == "Проверка"
    )
    assert (
        markers(
            dict(start, text="STATUS: 101% | test\n```\nSTATUS: 12% | example\n```")
        )
        == {}
    )
    assert markers(dict(start, text="STATUS: 100%"))["progress"]["percent"] == 99
    final = _summary(
        update,
        {
            "kind": "final",
            "state": "done",
            "ts": 400,
            "seq": 2,
            "text": "Header\nПРЕДЛОЖЕНИЕ: Первое\nSUGGESTION: Second\nSUGGESTION: Second\n"
            "VORSCHLAG 2: Drittes\nSUGGESTION: more",
        },
    )
    assert final["suggestions"] == ["Первое", "Second", "Drittes"]
    assert "text" not in final and "Header" not in json.dumps(final)


@pytest.mark.parametrize(
    "example",
    [
        "~~~~markdown\n```python\n{}\n```\n~~~~",
        "````markdown\n```\n{}\n````",
        "  ~~~\n~~~text\n{}\n   ~~~~~  ",
        "```\n    ```\n{}\n```",
        "    {}",
        "\t{}",
        "  \t{}",
    ],
)
def test_markdown_examples_never_publish_markers(example):
    for kind, marker in [("progress", "STATUS: 80%"), ("final", "SUGGESTION: example")]:
        event = ActivityEvent(
            run="app",
            execution="job",
            agent="worker",
            title="Example",
            seq=0,
            kind=kind,
            state="done" if kind == "final" else "working",
            ts=1,
            text=example.format(marker),
        )
        assert markers(event.model_dump()) == {}


def test_public_text_still_rejects_whitespace_only():
    with pytest.raises(ValidationError):
        ActivityEvent(
            run="app",
            execution="job",
            agent="worker",
            title="Example",
            seq=0,
            kind="status",
            state="working",
            text="    \t\n",
        )


@pytest.mark.parametrize("closing", ["````", "`````"])
def test_markers_resume_after_matching_or_longer_fence(closing):
    text = f"  ````markdown\n~~~\n```\n{closing}\t\n   STATUS: 41%\nSUGGESTION: real"
    event = {"text": text, "ts": 1}
    assert markers(dict(event, kind="status"))["progress"]["percent"] == 41
    assert markers(dict(event, kind="final")) == {"suggestions": ["real"]}


def test_duration_samples_require_matching_successful_history():
    samples = Durations()
    current = {
        "run": "a",
        "agent": "same",
        "state": "working",
        "kind": "progress",
        "title": "Search",
        "started_ms": 50000,
        "model": "v1",
    }
    for run, model, state, title in [
        ("b", "v1", "done", "Search"),
        ("a", "v2", "done", "Search"),
        ("a", "v1", "stopped", "Search"),
        ("a", "v1", "done", "Apply"),
    ]:
        samples.observe(
            dict(
                current,
                id=run + model + title,
                run=run,
                model=model,
                title=title,
                started_ms=0,
                kind="final",
                ts=300,
                state=state,
            )
        )
    for duration in (300, 100):
        samples.observe(
            dict(
                current,
                id=str(duration),
                state="done",
                kind="final",
                ts=duration,
                started_ms=0,
            )
        )
    assert samples.estimate(current) == current
    samples.observe(
        dict(current, id="mid", state="done", kind="final", ts=200, started_ms=0)
    )
    assert samples.estimate(current) == dict(current, typical_ms=200, sample_count=3)
    assert "typical_ms" not in current
    for i in reversed(range(1000, 1050)):
        samples.observe(
            dict(current, id=str(i), state="done", kind="final", ts=i, started_ms=0)
        )
    assert samples.estimate(current)["sample_count"] == 12
    assert samples.estimate(current)["typical_ms"] == 1043
    assert "typical_ms" not in samples.estimate(dict(current, state="blocked"))
    assert "typical_ms" not in samples.estimate(dict(current, started_ms=400))


def test_tool_projection_does_not_read_journal_or_hold_labels_and_ends_with_job():
    view = ActivityIndex()
    row = {
        "id": _key("a", "job"),
        "run": "a",
        "execution": "job",
        "seq": 1,
        "agent": "worker",
        "kind": "progress",
        "state": "working",
        "started_ms": 10,
        "ts": 13,
    }
    view.apply({"new_val": row})
    before = view.snapshot()
    events = [
        {
            "kind": "tool.start",
            "span_id": "find",
            "ts": 17,
            "tool": "search",
            "label": "Not on overview",
        },
        {"kind": "tool.start", "span_id": "earlier", "ts": 15, "tool": "read"},
    ]
    view.observe_tools(TraceBatch(run="b", execution="job", events=events))
    assert before == view.snapshot()
    view.observe_tools(TraceBatch(run="a", execution="job", events=events))
    assert view.snapshot()["activity"] == [
        dict(row, last_tool={"ts": 17, "name": "search"})
    ]
    assert before["activity"] == [row]
    done = dict(row, state="done", kind="final", seq=2, ts=20)
    view.apply({"old_val": row, "new_val": done})
    view.observe_tools(TraceBatch(run="a", execution="job", events=events))
    assert view.snapshot()["activity"] == [done]
    assert not view.tools


def test_journal_projects_tool_only_after_successful_append():
    class Journal(RethinkJournal):
        def _connection(self):
            return nullcontext()

    journal = Journal(ActivityLog(Mock()))
    observe = journal.log.view.observe_tools = Mock()
    batch = TraceBatch(
        run="demo",
        execution="job",
        events=[{"kind": "tool.start", "span_id": "find", "ts": 17, "tool": "search"}],
    )
    receipt = {"accepted": 1}
    journal.trace_log.append = AsyncMock(side_effect=[OSError(), receipt])
    with pytest.raises(OSError):
        asyncio.run(journal.record_trace(batch))
    observe.assert_not_called()
    assert asyncio.run(journal.record_trace(batch)) is receipt
    observe.assert_called_once_with(batch)


@pytest.mark.parametrize("filename", ["relative", "/tmp/sub/../other", "x\0y"])
def test_mapping_never_accepts_relative_roots(filename):
    with pytest.raises(ValidationError):
        RethinkSettings(type="rethinkdb", live_projects={"demo": filename})
    with pytest.raises(ValidationError):
        RethinkSettings(type="rethinkdb", live_sources=filename)


def test_global_roadmap_is_unambiguous(tmp_path):
    live = LiveStatus(
        {"a": str(tmp_path), "b": str(tmp_path)}, sources=str(tmp_path / "empty")
    )
    assert live.snapshot(None)["project"] is None
    assert live.snapshot("a")["project"] == "a"
    assert live.snapshot("other")["project"] is None


def test_native_live_status_uses_token_and_never_takes_a_path(tmp_path, monkeypatch):
    pytest.importorskip("rethinkdb")
    from src.holostark.rethink import RethinkWorkspace

    config = tmp_path / "console.yaml"
    sources = tmp_path / "observer.toml"
    sources.write_text("sources = []")
    config.write_text(
        json.dumps(
            {
                "board": {
                    "type": "rethinkdb",
                    "live_sources": str(sources),
                    "live_projects": {"demo": str(tmp_path)},
                }
            }
        )
    )
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(config))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    monkeypatch.setattr(RethinkWorkspace, "_watch", AsyncMock())
    folder = tmp_path / "docs"
    folder.mkdir(parents=True)
    (folder / "roadmap.json").write_text(
        '{"phases":[{"name":"Release","state":"review"}]}'
    )
    server = create_app(native=False)
    with TestClient(server, base_url=BASE) as client:
        assert server.state.live_status.limits._config == sources
        html = client.get("/").text
        token = re.search(r'name="voice-token" content="(.*?)"', html)[1]
        headers = {"x-voice-token": token}
        assert client.get(PATH).status_code == 403
        assert (
            client.get(
                PATH, headers={**headers, "Origin": "https://example.com"}
            ).status_code
            == 403
        )
        assert (
            client.get(PATH + "?project=..%2Fetc", headers=headers).status_code == 422
        )
        assert client.post(PATH, headers=headers).status_code == 405
        data = client.get(PATH, headers=headers)
        snapshot = data.json()
        assert snapshot["project"] == "demo"
        if os.name == "posix":
            assert snapshot["roadmap"]["phases"][0]["state"] == "review"
        else:
            assert snapshot["roadmap"] is None
        assert not snapshot["limits"]["windows"] and str(tmp_path) not in data.text
        other = client.get(PATH + "?project=elsewhere", headers=headers).json()
        assert other["project"] is None and not other["roadmap"]
        assert "images" not in snapshot and "images" not in other
        removed = PATH + "/images/demo/" + "a" * 32
        assert client.get(removed).status_code == 404
        assert client.get(removed, headers=headers).status_code == 404
        for name in (
            "live-status.css",
            "live-bots.js",
            "live-cards.js",
            "live-model.js",
            "live-status.js",
        ):
            assert client.get("/assets/" + name).status_code == 200
        assert client.get("/assets/live_status.py").status_code == 404
    with TestClient(
        create_app(native=False, display_factory=None), base_url=BASE
    ) as client:
        assert client.get(PATH).status_code == 404
