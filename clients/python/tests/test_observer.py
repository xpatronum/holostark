"""Only synthetic JSONL files, SQLite fixtures and mocked receipts are used."""

import asyncio
import json
import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock

import pytest

from holostark_tracing import HoloStarkBoard, observe
from holostark_tracing.codex_events import read_events
from holostark_tracing.observe import Source, collect, collect_traces


def row(record, **payload):
    data = {"type": record, "timestamp": "2025-01-02T10:00:00.123Z", "payload": payload}
    return (json.dumps(data, ensure_ascii=False) + "\n").encode()


META = row("session_meta", id="thread", base_instructions="private")


def start(turn="root", parent=None, path=None):
    attr = dict(
        turn_id=turn, root_turn_id="root" if parent else turn, parent_turn_id=parent, initiating_agent_path=path
    )
    return row("event_msg", type="task_started", turn_id=turn, turn_attribution=attr)


def reply(text="private", phase="commentary", role="assistant", **extra):
    content = [{"type": "output_text", "text": text}, {"type": "other", "text": "private"}]
    return row("response_item", type="message", role=role, status="completed", phase=phase, content=content, **extra)


def end(text="private", turn="root"):
    return row("event_msg", type="task_complete", turn_id=turn, last_agent_message=text)


def usage(response="private-id", turn="root", thread="thread", **updates):
    totals = dict(input_tokens=42, cached_input_tokens=40, output_tokens=10, reasoning_output_tokens=2)
    return row(
        "token_usage_record",
        thread_id=thread,
        turn_id=turn,
        model="test-v1",
        response_id=response,
        turn_token_usage=totals | updates,
        thread_token_usage={"input_tokens": 1_000_000},
        usage={"input_tokens": 20, "output_tokens": 2, "prompt": "private"},
    )


def call(identifier):
    return row("response_item", type="function_call", call_id=identifier, name="search", arguments="private")


def link(identifier, target):
    return row("event_msg", type="sub_agent_activity", kind="interacted", event_id=identifier, agent_thread_id=target)


def source(path, **options):
    return Source(run="main", agent="worker", title="Search", path=str(path), root_turn_id="root", **options)


def test_public_markdown_keeps_leading_code_indentation(tmp_path):
    path = tmp_path / "session.jsonl"
    path.write_bytes(META + start() + reply("    STATUS: 80%") + end("\tSUGGESTION: example"))
    events, _ = read_events(path, root_turn_id="root", messages=True)
    assert [row["text"] for row in events if "text" in row] == ["    STATUS: 80%", "\tSUGGESTION: example"]


def test_select_only_visible_responses_with_explicit_opt_in(tmp_path):
    path = tmp_path / "session.jsonl"
    path.write_bytes(
        META
        + start("earlier")
        + reply()
        + end(turn="earlier")
        + start()
        + row("response_item", type="reasoning", summary="private")
        + row("response_item", type="function_call_output", output="private")
        + reply(role="user")
        + reply(role="developer")
        + reply(phase="analysis")
        + reply(phase="final_answer")
        + reply(thread_id="another")
        + reply(turn_id="earlier")
        + reply("token=private")
        + reply("See /private/source or https://example.invalid/private?q=private")
        + reply("Building index")
        + end("Done")
        + start("later")
        + reply()
        + end(turn="later")
    )
    hidden, checkpoint = read_events(path, root_turn_id="root")
    assert [e["kind"] for e in hidden] == ["status", "final"]
    assert all("text" not in e for e in hidden)
    events, checkpoint = read_events(path, root_turn_id="root", messages=True)
    assert [e["kind"] for e in events] == ["status", "progress", "progress", "final"]
    assert [e["seq"] for e in events] == list(range(4))
    assert events[2]["text"] == "Building index" and events[3]["text"] == "Done"
    assert "private" not in repr((events, checkpoint))
    assert checkpoint["complete"]
    assert read_events(path, checkpoint, root_turn_id="root") == ([], checkpoint)


def test_meter_is_per_turn_cumulative_monotonic_and_independent_from_response_deltas(tmp_path):
    path = tmp_path / "session.jsonl"
    path.write_bytes(
        META
        + start()
        + usage(turn="older")
        + usage(thread="other")
        + row("event_msg", type="token_count")
        + usage()
        + usage()
        + usage(input_tokens=41)
        + usage(output_tokens=False)
        + usage(cached_input_tokens=43)
        + usage(output_tokens=11, reasoning_output_tokens=14)
        + usage("other", input_tokens=60, output_tokens=30)
        + row("event_msg", type="turn_aborted", turn_id="root")
    )
    events, checkpoint = read_events(path, root_turn_id="root")
    assert [e.get("usage", {}).get("input_tokens") for e in events] == [None, 42, 60, 60]
    assert events[-1]["model"] == "test-v1"
    assert events[-1]["state"] == "stopped" and checkpoint["complete"]
    traces, _ = read_events(path, root_turn_id="root", traces=True)
    assert [event["usage"] for event in traces] == [{"input_tokens": 20, "output_tokens": 2}] * 2
    assert "private" not in repr(traces)


def test_partial_line_bounded_reads_and_deterministic_retry_after_append(tmp_path):
    path = tmp_path / "session.jsonl"
    partial = reply("café")
    cut = partial.index("é".encode()) + 1
    path.write_bytes(META + start() + usage() + partial[:cut])
    first, checkpoint = read_events(path, root_turn_id="root", messages=True)
    assert checkpoint["offset"] == path.stat().st_size - cut
    assert read_events(path, checkpoint, root_turn_id="root") == ([], checkpoint)
    with path.open("ab") as file:
        file.write(partial[cut:] + row("compacted", message="private" * 1000) + usage(output_tokens=18) + end("Done"))
    while not checkpoint["complete"]:
        part, updated = read_events(
            path, json.loads(json.dumps(checkpoint)), root_turn_id="root", messages=True, limit=512
        )
        assert 0 < updated["offset"] - checkpoint["offset"] <= 512
        first.extend(part)
        checkpoint = updated
    assert first == read_events(path, root_turn_id="root", messages=True)[0]
    assert first[2]["text"] == "café"
    with pytest.raises(ValueError):
        read_events(path, checkpoint, root_turn_id="other")


def test_trace_pairs_tools_and_hides_patch_content_and_names(tmp_path):
    path = tmp_path / "session.jsonl"
    path.write_bytes(
        META
        + start()
        + row(
            "response_item",
            type="custom_tool_call",
            name="exec",
            call_id="private",
            input="await tools.exec_command(private)",
        )
        + row("response_item", type="custom_tool_call_output", call_id="private", output="private")
        + row(
            "event_msg", type="patch_apply_end", turn_id="root", call_id="change", success=True, changes={"private": {}}
        )
        + row("event_msg", type="context_compacted")
        + row("event_msg", type="context_compacted", thread_id="another")
        + end()
    )
    events, cursor = read_events(path, root_turn_id="root", traces=True)
    assert [e["kind"] for e in events] == ["tool.start", "tool.result", "patch.end", "context.compacted"]
    assert events[0]["span_id"] == events[1]["span_id"] and events[0]["label"] == "tools.exec_command"
    assert events[1]["outcome"] == "received"
    assert events[2]["files"] == [] and events[2]["hidden_files"] == 1
    assert "private" not in repr((events, cursor))


async def test_poll_retries_before_advancing_cursor_and_replays_acknowledged_traces_only(tmp_path, caplog):
    path = tmp_path / "session.jsonl"
    path.write_bytes(META + start() + usage() + call("first"))
    job = source(path)
    enabled = job.model_copy(update={"traces": True})
    board = AsyncMock(spec=HoloStarkBoard)
    board.activity.side_effect = [None, RuntimeError("private")]
    assert await collect([job], tmp_path, board) == 0
    assert not job.checkpoint(tmp_path).exists()
    assert await collect_traces([enabled], tmp_path, board) == 0
    first = board.activity.await_args_list[0].args[0]
    board.activity.reset_mock(side_effect=True)
    assert await collect([job], tmp_path, board) == 2
    assert first == board.activity.await_args_list[0].args[0]
    with path.open("ab") as log:
        log.write(call("later") + end())
    assert await collect_traces([job], tmp_path, board) == 0
    assert await collect_traces([enabled], tmp_path, board) == 2
    assert [e["kind"] for e in board.trace.await_args.args[2]] == ["model.usage", "tool.start"]
    assert await collect_traces([enabled], tmp_path, board) == 0
    assert board.trace.await_args.args[:2] == ("main", first["execution"])
    assert await collect([job], tmp_path, board) == 1
    assert await collect_traces([enabled], tmp_path, board) == 1
    assert await collect([job], tmp_path, board) == 0
    assert board.trace.await_args_list[0] != board.trace.await_args_list[1]
    assert "private" not in repr(board.mock_calls) + caplog.text


async def test_batch_rollback_does_not_change_activity_or_block_other_sources(tmp_path, caplog):
    path = tmp_path / "thread.jsonl"
    path.write_bytes(META + start() + b"".join(call(str(i)) for i in range(129)) + end())
    job = source(path, traces=True)
    other = job.model_copy(update={"run": "second"})
    board = AsyncMock(spec=HoloStarkBoard)
    await collect([job, other], tmp_path, board)
    position = job.checkpoint(tmp_path).read_bytes()
    receipt = job.checkpoint(tmp_path / "traces")
    board.trace.side_effect = [None, RuntimeError("private"), None, None]
    assert await collect_traces([job, other], tmp_path, board) == 129
    assert [len(req.args[2]) for req in board.trace.await_args_list] == [128, 1, 128, 1]
    assert "private" not in caplog.text
    sent = board.trace.await_args_list[:2]
    assert not receipt.exists()
    board.trace.reset_mock(side_effect=True)
    assert await collect_traces([job, other], tmp_path, board) == 129
    assert board.trace.await_args_list == sent
    assert receipt.stat().st_mode & 0o777 == 0o600
    assert receipt.parent.stat().st_mode & 0o777 == 0o700
    assert json.loads(receipt.read_bytes())["closed"]
    assert job.checkpoint(tmp_path).read_bytes() == position
    assert await collect_traces([job, other], tmp_path, board) == 0


async def test_opt_in_child_retry_only_resolves_known_targets_after_acknowledgement(tmp_path, monkeypatch):
    folder = tmp_path / "sessions"
    folder.mkdir()
    path = folder / "thread.jsonl"
    path.write_bytes(META + start() + call("first") + link("first", "private-child"))
    job = source(path, children=True, traces=True, messages=True, labels={"/root/search": "Search documents"})
    board = AsyncMock(spec=HoloStarkBoard)
    child = folder / "child.jsonl"
    child.write_bytes(
        row("session_meta", id="private-child", parent_thread_id="thread", agent_path="/root/search")
        + start()
        + reply()
        + call("parent")
        + end()
        + start("private-turn", "root", "/root")
        + reply()
    )
    with closing(sqlite3.connect(tmp_path / "state_5.sqlite")) as db, db:
        db.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT)")
        db.execute("CREATE TABLE thread_spawn_edges (parent_thread_id TEXT, child_thread_id TEXT)")
        db.execute("INSERT INTO threads VALUES (?,?)", ("private-child", str(child)))
        db.execute("INSERT INTO thread_spawn_edges VALUES (?,?)", ("thread", "private-child"))
    board.activity.side_effect = [None, RuntimeError("missing receipt")]
    assert await collect([job], tmp_path, board) == 1
    assert await collect_traces([job], tmp_path, board) == 1
    pending = job.checkpoint(tmp_path / "traces").read_bytes()
    assert b"private-child" not in pending and b"pending" in pending
    assert await collect_traces([job], tmp_path, board) == 0
    with child.open("ab") as log:
        log.write(link("back", "thread") + end(turn="private-turn"))
    with path.open("ab") as log:
        log.write(link("foreign", "other") + end("Done"))
    board.activity.reset_mock(side_effect=True)
    assert await collect([job], tmp_path, board) == 3
    assert await collect_traces([job], tmp_path, board) == 2
    root, first, final = [req.args[0] for req in board.activity.await_args_list]
    assert root["execution"] == first["parent"] == final["parent"]
    assert first["title"] == "Search documents" and root["text"] == "Done"
    links = [req.args[2][0] for req in board.trace.await_args_list[1:]]
    assert sorted(e["target"] for e in links) == [first["agent"], "worker"]
    assert next(e for e in links if e["target"] == "worker")["target_execution"] == root["execution"]
    assert "target_thread" not in repr(links) and "private" not in repr(board.mock_calls)
    monkeypatch.setattr(observe, "_linked_children", lambda *_: pytest.fail("No discovery after completion"))
    assert await collect([job], tmp_path, board) == 0
    assert await collect_traces([job], tmp_path, board) == 0


async def test_replaced_log_cannot_publish_new_thread(tmp_path):
    path = tmp_path / "thread.jsonl"
    path.write_bytes(META + start() + call("first") + end())
    job = source(path, traces=True)
    board = AsyncMock(spec=HoloStarkBoard)
    await collect([job], tmp_path, board)
    path.write_bytes(path.read_bytes().replace(b"thread", b"second"))
    assert await collect_traces([job], tmp_path, board) == 0
    board.trace.assert_not_awaited()


async def test_listener_releases_lock_on_cancellation(tmp_path, monkeypatch):
    folder = tmp_path / "activity"
    config = tmp_path / "activity.toml"
    config.write_text("sources = []")
    called = asyncio.Event()

    async def once(*_):
        called.set()

    monkeypatch.setattr(observe, "collect", once)
    for _ in range(2):
        called.clear()
        runner = asyncio.create_task(observe.follow(config, folder))
        await asyncio.wait_for(called.wait(), 1)
        with pytest.raises(TimeoutError):
            await observe.follow(config, folder)
        runner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await runner


def test_strict_local_configuration(tmp_path):
    with pytest.raises(ValueError):
        source("https://example.invalid/session.jsonl")
    with pytest.raises(ValueError):
        source(tmp_path / "thread.jsonl", board="https://example.invalid")
    with pytest.raises(ValueError):
        source(tmp_path / "thread.jsonl", messages="true")
    with pytest.raises(ValueError):
        HoloStarkBoard(port=65536)


async def test_unavailable_child_index_does_not_block_root_traces(tmp_path):
    folder = tmp_path / "sessions"
    folder.mkdir()
    path = folder / "thread.jsonl"
    path.write_bytes(META + start() + call("first") + link("first", "child") + end())
    board = AsyncMock(spec=HoloStarkBoard)
    job = source(path, children=True, traces=True)
    assert await collect([job], tmp_path, board) == 2
    assert await collect_traces([job], tmp_path, board) == 1
    assert not (tmp_path / "state_5.sqlite").exists()
    assert await collect_traces([job], tmp_path, board) == 0


async def test_selected_turn_never_opens_unlinked_siblings_or_files_outside_sessions(tmp_path, monkeypatch):
    folder = tmp_path / "sessions"
    folder.mkdir()
    path = folder / "root.jsonl"
    path.write_bytes(META + start() + link("one", "first") + link("outside", "outside") + end())
    with closing(sqlite3.connect(tmp_path / "state_5.sqlite")) as db, db:
        db.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT)")
        db.execute("CREATE TABLE thread_spawn_edges (parent_thread_id TEXT, child_thread_id TEXT)")
        for name, parent, agent, parent_turn in (
            ("first", "thread", "/root/one", "root"),
            ("second", "first", "/root/one/two", "first"),
            ("other", "thread", "/root/other", "root"),
            ("outside", "thread", "/root/outside", "root"),
        ):
            target = (tmp_path if name == "outside" else folder) / f"{name}.jsonl"
            target.write_bytes(
                row("session_meta", id=name, parent_thread_id=parent, agent_path=agent)
                + start(name, parent_turn, agent.rsplit("/", 1)[0])
                + (link("two", "second") if name == "first" else b"")
                + end(turn=name)
            )
            db.execute("INSERT INTO threads VALUES (?,?)", (name, str(target)))
            db.execute("INSERT INTO thread_spawn_edges VALUES (?,?)", (parent, name))
    read = observe.read_metadata

    def checked(file):
        assert file.parent == folder and file.stem in {"first", "second"}
        return read(file)

    monkeypatch.setattr(observe, "read_metadata", checked)
    board = AsyncMock(spec=HoloStarkBoard)
    job = source(path, children=True, traces=True)
    assert await collect([job], tmp_path, board) == 6
    assert await collect_traces([job], tmp_path, board) == 2
    root, child, nested = [req.args[0] for req in board.activity.await_args_list[::2]]
    assert nested["parent"] == child["execution"] and child["parent"] == root["execution"]


@pytest.mark.parametrize("delay", ["index", "file", "partial", "trace"])
async def test_finished_root_waits_for_confirmed_spawn_across_restarts(tmp_path, delay):
    folder = tmp_path / "sessions"
    folder.mkdir()
    path = folder / "root.jsonl"
    spawn = row("event_msg", type="sub_agent_activity", kind="started", event_id="spawn", agent_thread_id="child")
    path.write_bytes(META + start() + spawn + link("unknown", "outsider") + end())
    file = folder / "child.jsonl"
    child = (
        row("session_meta", id="child", parent_thread_id="thread", agent_path="/root/search")
        + start("child-turn", "root", "/root")
        + call("lookup")
        + end(turn="child-turn")
    )

    def index():
        with closing(sqlite3.connect(tmp_path / "state_5.sqlite")) as db, db:
            db.execute("INSERT INTO threads VALUES (?,?)", ("child", str(file)))
            db.execute("INSERT INTO thread_spawn_edges VALUES (?,?)", ("thread", "child"))

    with closing(sqlite3.connect(tmp_path / "state_5.sqlite")) as db, db:
        db.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT)")
        db.execute("CREATE TABLE thread_spawn_edges (parent_thread_id TEXT, child_thread_id TEXT)")
    if delay != "index":
        index()
    if delay == "trace":
        file.write_bytes(child)
    elif delay == "partial":
        file.write_bytes(child[:15])
    job = source(path, children=True, traces=True)
    board = AsyncMock(spec=HoloStarkBoard)
    assert await collect([job], tmp_path, board) == (4 if delay == "trace" else 2)
    if delay == "trace":
        file.unlink()
    assert await collect_traces([job], tmp_path, board) == 0
    assert not json.loads(job.checkpoint(tmp_path / "traces").read_bytes()).get("closed")

    # Reopen the state directory from a fresh configuration, as after a process restart.
    job = source(path, children=True, traces=True)
    if delay == "index":
        index()
    file.write_bytes(child)
    assert await collect([job], tmp_path, board) == (0 if delay == "trace" else 2)
    assert await collect_traces([job], tmp_path, board) == 2
    assert json.loads(job.checkpoint(tmp_path / "traces").read_bytes())["closed"]
    assert await collect([job], tmp_path, board) == await collect_traces([job], tmp_path, board) == 0
    assert [item.args[0]["kind"] for item in board.activity.await_args_list] == ["status", "final", "status", "final"]
    call_event, link_event = [item.args[2][0] for item in board.trace.await_args_list]
    assert call_event["kind"] == "tool.start" and link_event["relation"] == "spawn"
    assert link_event["target"] == board.activity.await_args_list[2].args[0]["agent"]


async def test_observer_drops_sensitive_model_tool_and_message_content(tmp_path):
    path = tmp_path / "session.jsonl"
    unsafe = "sk-" + "x" * 10
    path.write_bytes(
        META
        + start()
        + usage().replace(b"test-v1", unsafe.encode())
        + row("response_item", type="function_call", call_id="example", name=unsafe)
        + reply("Contact @example")
        + end("Done")
    )
    job = source(path, messages=True, traces=True)
    board = AsyncMock(spec=HoloStarkBoard)
    assert await collect([job], tmp_path, board) == 3
    assert await collect_traces([job], tmp_path, board) == 1
    assert unsafe not in repr(board.mock_calls) and "@example" not in repr(board.mock_calls)
    with pytest.raises(ValueError):
        source(path, role=unsafe)


async def test_periodic_observer_collects_late_spawn_exactly_once(tmp_path, monkeypatch):
    folder = tmp_path / "sessions"
    folder.mkdir()
    path = folder / "root.jsonl"
    spawn = row("event_msg", type="sub_agent_activity", kind="started", event_id="spawn", agent_thread_id="child")
    path.write_bytes(META + start() + spawn + end())
    file = folder / "child.jsonl"
    with closing(sqlite3.connect(tmp_path / "state_5.sqlite")) as db, db:
        db.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT)")
        db.execute("CREATE TABLE thread_spawn_edges (parent_thread_id TEXT, child_thread_id TEXT)")
        db.execute("INSERT INTO threads VALUES (?,?)", ("child", str(file)))
    config = tmp_path / "observer.toml"
    config.write_text(
        '[[sources]]\nrun="main"\nagent="worker"\ntitle="Search"\nroot_turn_id="root"\n'
        f"path={json.dumps(str(path))}\nchildren=true\ntraces=true\n"
    )
    board = AsyncMock(spec=HoloStarkBoard)
    board.__aenter__.return_value = board
    monkeypatch.setattr(observe, "HoloStarkBoard", lambda _: board)
    polls = 0

    async def tick(_):
        nonlocal polls
        polls += 1
        if polls == 1:
            assert board.activity.await_count == 2 and not board.trace.await_count
            file.write_bytes(
                row("session_meta", id="child", parent_thread_id="thread", agent_path="/root/search")
                + start("child-turn", "root", "/root")
                + call("lookup")
                + end(turn="child-turn")
            )
            with closing(sqlite3.connect(tmp_path / "state_5.sqlite")) as db, db:
                db.execute("INSERT INTO thread_spawn_edges VALUES (?,?)", ("thread", "child"))
        if polls == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(observe.asyncio, "sleep", tick)
    with pytest.raises(asyncio.CancelledError):
        await observe.follow(config, tmp_path / "state")
    assert board.activity.await_count == 4 and board.trace.await_count == 2
