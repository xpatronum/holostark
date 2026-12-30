# HoloStark tracing for Python

Follow an execution, see its children and inspect calls in **Screen → Projects → All agents → Calls**. This Python 3.11+ client posts to the local console. It needs no database credentials and creates no projects or channels.

## Report from a Python agent

From this directory, install the package with `python -m pip install .`. Start the console with the [interactive workspace service](../../docs/agents.md#start-a-workspace) or the [direct RethinkDB adapter](../../docs/workspace.md#local-rethinkdb). Set `run` to an existing channel ID. The default console port is 8097. The client supplies the console token and the matching loopback origin. The local-only SDK dashboard has no trace storage.

```python
import asyncio

from holostark_tracing import Activity, HoloStarkBoard


async def build_index():
    async with HoloStarkBoard() as board:
        job = Activity(board, run="search", agent="lead", title="Build an index")
        await job.start()
        child = job.child("indexer", "Index document titles")
        await child.start()
        async with child.tool("index", label="Normalize titles"):
            titles = {title.casefold() for title in ["Guide", "API", "Guide"]}
        await child.progress(f"Indexed {len(titles)} distinct titles")
        await child.finish("Index ready")
        await job.finish("Ready to search")


asyncio.run(build_index())
```

- Create one `Activity` per execution. Supply `task_id` on a root to associate it with an existing task. A child gets its own execution and counters.
- `status("Waiting for input", state="blocked")` can resume. `finish(...)` closes the execution. Retry a failed write with the same arguments on the same instance.
- Pass cumulative `usage={"input_tokens": 40, "output_tokens": 8}` on updates only when measured. Cached input and reasoning output are optional subsets. Do not add them to the totals.
- `tool()` records a name, optional label, duration and outcome. Recording is best effort. A failed telemetry request leaves the tool's return value or exception intact. Set `trace_tools=False` on the root to disable tool and spawn events for its tree.

The client rejects likely credentials and contacts in identifiers and labels before it contacts the console. Titles, labels and text passed by your code are visible on the board and stored in RethinkDB. Keep them free of secrets, personal details, prompts and raw results.

## Observe a selected Codex turn

The observer is optional. Keep the TOML file and state directory outside the repository. Replace the sample path, root turn ID and channel with local values.

```toml
[[sources]]
run = "search"
agent = "lead"
title = "Build an index"
path = "/absolute/path/to/selected.jsonl"
root_turn_id = "selected-turn"
traces = true
children = false
messages = false
```

```sh
python -m holostark_tracing.observe --config "$HOME/observer.toml" --state "$HOME/.holostark-observer"
```

Use `--port` to change the loopback port. The client ignores proxy environment variables and refuses redirects. The foreground process reloads the selection every four seconds. Stop with Ctrl+C. One process owns the state directory. Keep it private since checkpoints hold local identifiers and byte positions.

| Option | What reaches the board |
| --- | --- |
| Default | Selected turn lifecycle, configured agent and title, model and cumulative usage when available. Turn IDs are hashed. |
| `traces = true` | Tool names and outcomes, confirmed agent links, counts of changed files, per-response usage and context compaction events. The observer omits filenames, raw arguments, outputs and diffs. |
| `children = true` | Attributed child turns under the same root. Aliases hide thread IDs. Add a mapping such as `labels = { "/root/indexer" = "Index titles" }` to give children public titles. |
| `messages = true` | Completed public commentary and final text from the root. Set this only for turns you can share. Pattern filters can miss personal data. Child messages, prompts and private reasoning are excluded. |

The reader expects Codex JSONL with `session_meta`, `task_started` and `turn_attribution`. Child discovery additionally requires a `sessions` directory and the adjacent local `state_5.sqlite` index with thread spawn edges. It opens the index read-only. Only a child named by both the selected turn and a matching spawn edge is eligible. The reader checks child metadata and confines child files to that sessions tree. If a spawn arrives before its index entry or file, the observer keeps the branch open and retries on subsequent polls. A message to an unrelated peer cannot hold the tree open. These log formats can vary by Codex version.

Each read covers at most 4 MiB of records. Incomplete lines wait for the next poll. Oversize lines are skipped. The observer saves progress after the server acknowledges each slice, with an independent trace cursor for replay. Keep the selected turn, labels, child selection and message settings stable while importing. Enabling traces later can backfill calls up to the acknowledged activity position.

## Test

```sh
uv run --locked --group dev python -m pytest -q
```

Tests use synthetic records, temporary files and in-memory HTTP responses.
