"""One bound pass, one channel. Never use a developer's real socket in SDK tests."""

import asyncio
import json
import os
from textwrap import dedent
from unittest.mock import AsyncMock

import pytest

from holostark.agents import AgentError, RunResult, load_agent
from holostark.errors import Conflict, ProviderError

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX agent locks")


@pytest.fixture
def check(tmp_path):
    manifest = tmp_path / "reviewer.yaml"
    manifest.write_text("run: docs\nentrypoint: ./reviewer.py:check\n")
    worker = tmp_path / "reviewer.py"

    def run(code, workspace=None, publish=None):
        worker.write_text(dedent(code))
        events = []
        agent = load_agent(manifest, publish or events.append, workspace=workspace)
        return agent.run(), events

    return run


def test_local_event_callback_never_enables_network(check, tmp_path, monkeypatch):
    monkeypatch.setenv("HOLOSTARK_SOCKET", str(tmp_path / "unavailable.sock"))
    result, events = check("""
        async def check(ctx):
            await ctx.send("author", "not a local status")
            return "sent"
    """)
    assert result == RunResult.FAILED
    assert "--publish" in events[-1]["note"]
    assert "not a local status" not in str(events)
    assert not (tmp_path / "events").exists()


def test_messages_are_scoped_paged_and_do_not_mutate_history(check):
    workspace = AsyncMock()
    row = dict(id="p1", run="docs", author="author", agent="reviewer", text="private draft", ts=42)
    workspace.request_json.side_effect = [
        [row, dict(row, id="p2", author="reviewer", agent="editor"), dict(row, id="p3", agent="")],
        dict(row, id="p4", author="reviewer", agent="editor", text="ready"),
        dict(row, id="p5", author="reviewer", agent="", text="published"),
    ]
    result, events = check(
        """
        async def check(ctx):
            page = await ctx.messages(limit=3, before="older")
            assert [post.id for post in page] == ["p1", "p2", "p3"]
            assert page[0].text == "private draft"
            assert (await ctx.send("editor", "ready")).id == "p4"
            assert (await ctx.send(None, "published")).id == "p5"
            return "Checked"
    """,
        workspace,
    )
    assert result == RunResult.OK
    assert "private draft" not in json.dumps(events)
    read, direct, team = workspace.request_json.await_args_list
    assert read.kwargs["params"] == {"run": "docs", "agent": "reviewer", "before": "older", "limit": 3}
    assert direct.args == (
        "messages",
        {"run": "docs", "author": "reviewer", "agent": "editor", "text": "ready"},
    )
    assert team.args[1].get("agent") is None


@pytest.mark.parametrize(
    "operation",
    [
        "ctx.messages(limit=101)",
        "ctx.messages(limit=True)",
        "ctx.messages(before='bad/id')",
        "ctx.send('', 'none')",
        "ctx.send('editor', ' ')",
        "ctx.send('editor', 'x' * 8001)",
        "ctx.delegate(agent='../bad', task='test')",
        "ctx.delegate(agent='editor', task='x' * 4001)",
        "ctx.tasks.claim('../wrong')",
        "ctx.tasks.done('abc', 'x' * 4001)",
    ],
)
def test_invalid_arguments_never_reach_workspace(check, operation):
    workspace = AsyncMock()
    result, events = check(
        f"async def check(ctx):\n    await {operation}\n    return 'unexpected'\n", workspace
    )
    assert result == RunResult.FAILED
    assert events[-1]["state"] == "blocked"
    workspace.request_json.assert_not_called()


@pytest.mark.parametrize(
    "outcome",
    [
        ProviderError("sensitive"),
        Conflict("sensitive"),
        {"run": "wrong", "id": "p1", "agent": "editor", "author": "reviewer", "text": "sensitive", "ts": 2},
        {"run": "docs", "id": "p2", "agent": "elsewhere", "author": "reviewer", "text": "sensitive", "ts": 3},
        {},
    ],
)
def test_no_blind_retries_or_unconfirmed_receipts(check, outcome):
    workspace = AsyncMock()
    workspace.request_json.side_effect = [outcome]
    result, events = check(
        """
        async def check(ctx):
            await ctx.send("editor", "sensitive")
            return "Sent"
    """,
        workspace,
    )
    assert result == RunResult.FAILED
    assert workspace.request_json.await_count == 1
    assert "sensitive" not in str(events)


def test_session_and_task_handles_expire_with_the_invocation(check, monkeypatch):
    import builtins

    workspace = AsyncMock()
    saved = []
    monkeypatch.setattr(builtins, "remember_context", saved.append, raising=False)

    def on_status(event):
        if event["state"] == "done":
            with pytest.raises(ValueError, match="execution"):
                asyncio.run(saved[0][0].send("editor", "too late"))

    result, _ = check(
        """
        async def check(ctx):
            remember_context((ctx, ctx.tasks))
            return "Complete"
    """,
        workspace,
        publish=on_status,
    )
    assert result == RunResult.OK
    ctx, tasks = saved.pop()
    with pytest.raises((ValueError, AgentError), match="execution"):
        asyncio.run(ctx.send("editor", "late"))
    with pytest.raises((ValueError, AgentError), match="execution"):
        asyncio.run(tasks.claim("old"))
    workspace.request_json.assert_not_called()


def test_recover_owned_work_without_implicitly_replaying_a_claim(check):
    workspace = AsyncMock()
    item = dict(
        id="a1",
        run="docs",
        agent="reviewer",
        owner="reviewer",
        state="working",
        created_by="editor",
        title="Review",
        body="",
        result="",
    )
    workspace.request_json.side_effect = [
        item,
        [
            item,
            dict(item, id="a2", state="blocked"),
            dict(item, id="a3", state="done"),
            dict(item, id="a4", tracking=True),
            dict(item, id="a5", owner="other"),
        ],
        dict(item, state="done", result="Recovered"),
    ]
    result, _ = check(
        """
        async def check(ctx):
            await ctx.tasks.claim("a1")
            raise RuntimeError("interrupted")
    """,
        workspace,
    )
    assert result == RunResult.FAILED
    result, _ = check(
        """
        async def check(ctx):
            mine = await ctx.tasks.owned()
            assert [item.id for item in mine] == ["a1", "a2"]
            await ctx.tasks.done(mine[0].id, "Recovered")
            return "Recovered"
    """,
        workspace,
    )
    assert result == RunResult.OK
    assert [call.args[0] for call in workspace.request_json.await_args_list] == [
        "tasks/a1/claim",
        "tasks",
        "tasks/a1/done",
    ]


@pytest.mark.parametrize("legacy", [True, False])
def test_task_queue_distinguishes_legacy_lists_from_a_repeated_page(check, legacy):
    from holostark.hub.api.schemas import TASK_PAGE_SIZE

    workspace = AsyncMock()
    rows = [
        dict(
            id=f"a{i:03}", run="docs", agent="reviewer", created_by="editor", created_ts=42,
            owner=None, state="queued", title="Review", body="", result="",
        )
        for i in range(TASK_PAGE_SIZE)
    ]
    workspace.request_json.return_value = rows if legacy else {"items": rows, "more": True}
    outcome, _ = check(
        f"async def check(ctx):\n    assert len(await ctx.tasks.pending()) == {TASK_PAGE_SIZE}\n    return 'OK'\n",
        workspace,
    )
    if legacy:
        assert outcome == RunResult.OK
        workspace.request_json.assert_awaited_once()
        return
    assert outcome == RunResult.FAILED
    assert workspace.request_json.await_count == 2
    assert workspace.request_json.await_args.kwargs["params"]["after_id"] == f"a{TASK_PAGE_SIZE - 1:03}"


def test_public_sdk_annotations_are_inspectable():
    from typing import get_type_hints

    from holostark.agents import AgentContext, AgentMessage, AgentTask, IAgentWorkspace, TaskQueue

    assert get_type_hints(AgentContext.send)["return"] is AgentMessage
    assert get_type_hints(AgentContext.delegate)["return"] is AgentTask
    assert get_type_hints(AgentContext.tasks.fget)["return"] is TaskQueue
    assert get_type_hints(load_agent)["workspace"] == IAgentWorkspace | None


def test_task_transitions_are_scoped_and_verify_ownership(check):
    workspace = AsyncMock()
    row = dict(
        id="a1",
        run="docs",
        agent="reviewer",
        created_by="editor",
        owner=None,
        state="queued",
        title="Review",
        body="",
        result="",
    )
    working = dict(row, state="working", owner="reviewer")
    workspace.request_json.side_effect = [
        [row, dict(row, id="a2", agent=None), dict(row, id="a3", agent="other"), dict(working, id="a4")],
        working,
        dict(working, state="blocked", result="Retry"),
        row,
        dict(working, owner="other"),
    ]
    outcome, events = check(
        """
        async def check(ctx):
            task, = await ctx.tasks.pending()
            await ctx.tasks.claim(task.id)
            await ctx.tasks.blocked(task.id, "Retry")
            await ctx.tasks.release(task.id)
            await ctx.tasks.claim(task.id)
            return "Unexpected success"
    """,
        workspace,
    )
    assert outcome == RunResult.FAILED
    assert "receipt" in events[-1]["note"]
    fetch, *changes = workspace.request_json.await_args_list
    assert fetch.kwargs["params"] == {"run": "docs", "agent": "reviewer", "view": "pending"}
    assert [call.args[0] for call in changes] == [
        "tasks/a1/claim",
        "tasks/a1/blocked",
        "tasks/a1/release",
        "tasks/a1/claim",
    ]
    assert [call.args[1] for call in changes] == [
        {"run": "docs", "agent": "reviewer", "result": value} for value in ("", "Retry", "", "")
    ]


def test_foreign_page_and_unconfirmed_assignment_are_not_returned(check):
    workspace = AsyncMock()
    message = dict(id="p1", run="other", agent="reviewer", author="editor", text="sensitive", ts=1)
    workspace.request_json.side_effect = [
        [message],
        [dict(message, run="docs", agent="other")],
        dict(
            id="a1",
            run="docs",
            agent="other",
            created_by="reviewer",
            owner=None,
            state="queued",
            title="Check",
            body="",
            result="",
        ),
    ]
    result, events = check(
        """
        from holostark.agents import AgentError

        async def check(ctx):
            for job in (ctx.messages(), ctx.messages(), ctx.delegate("editor", "Check")):
                try:
                    await job
                except AgentError:
                    continue
                raise AssertionError
            return "Rejected unexpected responses"
    """,
        workspace,
    )
    assert result == RunResult.OK
    assert workspace.request_json.await_count == 3
    assert "sensitive" not in str(events)
