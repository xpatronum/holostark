# Agents in HoloStark

The voice console, projects, tasks and reports share [one screen](http://127.0.0.1:8097/#board). HoloStark ships the [workspace API](../src/holostark/hub/api/serve.py) and [agent CLI](../src/holostark/hub/cli.py). The API runs separately so workers can report while the voice console is restarting. It listens on a private Unix socket. The only browser port is 8097.

## Start a workspace

On macOS or Linux, install Docker Compose, uv and a signed-in Codex CLI. Run these commands from the HoloStark checkout in one terminal.

```sh
docker compose -f docker-compose.rethinkdb.yaml up -d --wait
uv run --extra board holostark-workspace
```

In a second terminal, check the socket and start the console.

```sh
curl --unix-socket "$HOME/.local/share/holostark/board/api.sock" http://127.0.0.1/readyz
uv run --extra board holostark run --no-mic --config configs/agents.example.yaml
```

Remove `--no-mic` for voice. To preserve your existing configuration, copy the `board` and `delegation` sections from [the example](../configs/agents.example.yaml) into `configs/console.local.yaml` and restart the console normally. Keep your existing speech, wake word and monitor settings. Web search is enabled explicitly in the example and can be disabled independently for each Codex harness. Provider requests can consume subscription or API limits.

## Assign work

* Open **Экран → Проекты → + Агент**. Enter a title, choose an enabled provider and describe the task. The result appears under the assigned agent in the configured channel, initially `jarvis`.
* With the Codex assistant, try “Джарвис, запусти двух агентов параллельно. Пусть один сравнит SQLite и DuckDB для аналитики, второй проверит ограничения по памяти. Дождись отчётов и дай сводку.” The screen follows the delegated work. For a long job, ask for progress in the same conversation or open the card later.
* Use **Стоп** while a job runs. From its card, **Продолжить** starts a follow-up with up to four previous exchanges. **Повторить** retries the interrupted task or repeats the original assignment. It starts a fresh provider turn. An unconfirmed remote stop disables retry to avoid duplicate work.
* The example allows three concurrent jobs across the console and up to three launches per assistant turn. Each job has a 120-second timeout. The console retains up to 48 jobs for control. Starting a new conversation clears model access to previous jobs. Reports and status history persist in RethinkDB across restarts. Process handles and conversation context live only in memory.

The Codex assistant gets the `manage_agents` tool only when `delegation` is configured. Its actions are `spawn`, `list`, `status`, `wait`, `send`, `stop` and `resume`. Voice controls apply to that conversation's own children. Native Codex delegation, shell commands and Codex hooks remain disabled inside this harness. HoloStark starts each worker through its own provider and publishes the card before starting work. Child Codex harnesses have no board, Python, approval or delegation tools. For Hermes, enable the optional block in the example and configure a restricted gateway profile. The gateway determines which tools it can run.

## Connect another agent

The [runtime](../src/holostark/agents.py) separates execution (`IAgentRuntime`) from publishing cards and reports (`IAgentRegistry`). Codex and Hermes share a bounded pool of [harnesses](../src/harness/mask.py). [Local controls](../src/holostark/controls.py) expose the operations supported by each process or scheduled monitor. A status message alone never grants control.

1. Choose a channel ID (`run`) and a stable worker ID (`agent`). Two different IDs in the same channel produce two cards. The callsign is a display label. Use the same ID pair for all updates to one card.
2. Send milestones to the socket through the CLI. Replace `demo` with the channel ID copied from the screen. The first update creates the card. The [status contract](../src/holostark/hub/api/schemas.py) accepts `queued`, `working`, `blocked`, `done` and `stopped`. Keep notes short and free of private data.
3. For manual controls, configure a [process or monitor](workspace.md#manual-agent-controls) with the matching IDs. Keep executables and personal settings outside the public repository. Private monitor endpoints and callsign overrides can be supplied by a trusted module implementing [IWorkspaceExtension](../src/holostark/hub/extension.py) through `HOLOSTARK_HUB_EXTENSION` on the workspace process. This module runs as the workspace owner.

```sh
uv run --extra board holostark-agent update analyst working 'Reading sources' --title 'Compare tools' --run demo
uv run --extra board holostark-agent messages --agent analyst --run demo
uv run --extra board holostark-agent update analyst done 'Comparison complete' --run demo
```

The client posts to `/api/status`. The workspace updates the card and retains up to 250 events per card. RethinkDB changefeeds notify the workspace. The browser reads the board through the local console. Agents need no database credentials. For an assigned queue task, claim it before work and finish or release it separately. Use `holostark-agent --help` for task, discussion and report commands.

## Native Python agents

A persistent worker implements [IAgent](../src/holostark/agent.py). Extend the contract with typed domain methods in the worker package. A trusted workspace extension can register an instance at startup. Importing the package, reading status and resuming a worker must leave scheduling to its owner.

```python
from src.holostark.agent import AgentRegistry, IAgent
from src.holostark.hub.extension import agents
from my_workers import Indexer


def register_agents(registry: AgentRegistry) -> None:
    registry.register("indexer", Indexer())


async def indexer_state():
    host = agents().require("indexer", IAgent)
    return await host.status()
```

Use the specific contract in `require` for domain operations. The registry checks the instance before returning its host. Use `await host.change(...)` for short control changes. The host serializes them even when a caller disconnects. Keep long operations outside this lock so that pause remains available. The worker must enforce exclusive execution across processes. A scheduler can call `agent.run()` directly or use `await host.run()` in an event loop. A successful pass can have zero deliveries.

Expose only explicitly chosen actions through validated routes. Never resolve a browser-supplied method name. [Native agent tests](../tests/test_native_agents.py) exercise registration, cancellation and type checks.

## Monitor a worker or an external result

A trusted [IMonitor](../src/holostark/hub/monitoring.py) provides one read-only observation. Use it for an agent, an existing queue, a backup or another process. Monitoring grants no control over the worker. The workspace never imports an adapter from a URL parameter.

For a new integration, save this module as `local_checks.py` on the workspace's Python path. This example reports the age of an existing local backup. It reads only the file metadata.

```python
from pathlib import Path
from time import time_ns

from src.holostark.hub.extension import DefaultExtension
from src.holostark.hub.monitoring import Finding, Metric, Observation


class Backup:
    def observe(self) -> Observation:
        path = Path.home() / "data" / "latest.backup"
        age = (time_ns() - path.stat().st_mtime_ns) // 1_000_000_000
        issues = []
        if age > 3600:
            issues.append(Finding(code="overdue", level="warning", title="Backup is overdue"))
        return Observation(
            summary="Local backup",
            metrics=[Metric(key="age", label="Age in seconds", value=age)],
            findings=issues,
        )


class Workspace(DefaultExtension):
    def register_monitors(self, registry, agents):
        registry.register("storage", "backups", "Backup", Backup())


workspace_extension = Workspace()
```

Start the workspace with `HOLOSTARK_HUB_EXTENSION=local_checks`. For an existing extension, keep the current setting and add the `register_monitors(registry, agents)` function to that module. To reuse a worker, pass `agents.require("indexer", IAgent).agent` into your adapter. The reader calls only its synchronous `observe()` method. Add a registration for each distinct pair of run and agent IDs.

```sh
holostark-agent monitors
holostark-agent monitors --run storage --agent backups
```

The [workspace route](../src/holostark/hub/api/serve.py) accepts `GET /api/monitors` over the private socket. Optional filters are `run` and `agent`. It stays available if the database goes offline. The interactive console uses its existing authenticated connection. With `board.interactive: true`, open the board or the agents tab and expand a row to inspect metrics and findings. The browser checks the selected scope every 30 seconds while visible. The hub caches observations in memory and writes no samples or probe errors to the database. Keep durable outcomes in the existing result and report APIs.

Use `owner` only for a necessary decision, `warning` for degraded operation and `error` for failures. All text is visible to workspace readers. Return aggregate values and fixed descriptions. Exclude credentials, messages, file paths and exception details. For an existing snapshot, supply its original `observed_ms` in Unix milliseconds. For a live measurement, omit the field.

`MonitorPolicy` defaults to a 30-second cache, two seconds per read and a five-minute freshness limit. Clients see `timeout`, `unavailable`, `invalid` or `stale` when applicable. Late results are discarded. Concurrent readers share one call per source, with up to 24 registered sources in each workspace process. Blocking reads run on separate threads. Set explicit timeouts in your adapter because a Python thread can outlive a request. Opening the dashboard never starts a scheduler, submits work or retries an uncertain delivery.

## Observe external Codex subagents

For Codex sessions outside the voice console, merge these two entries into the existing `hooks` object in `~/.codex/hooks.json`. Use the absolute path to this checkout and preserve unrelated hooks. The script runs with a standard library Python 3 interpreter.

```json
{
  "hooks": {
    "SubagentStart": [{"hooks": [{"type": "command", "command": "python3 -I -B /absolute/path/to/holostark/src/holostark/hub/cli.py hook"}]}],
    "SubagentStop": [{"hooks": [{"type": "command", "command": "python3 -I -B /absolute/path/to/holostark/src/holostark/hub/cli.py hook"}]}]
  }
}
```

Open `/hooks` in Codex and review the two definitions after installing or changing them. See the [Codex hook reference](https://developers.openai.com/codex/hooks/). Only events delivered by the client can be displayed. No history is imported. The channel combines the project name and a short session identifier unless `HOLOSTARK_RUN` is set. The worker ID combines role and a short agent identifier. Set `HOLOSTARK_MODE=passive` to omit the queue hint.

Start and stop events are written to the private `events` folder next to the socket before delivery. The workspace retries queued events in order. It remembers the latest 250 delivery IDs per card. A stop updates only an active card and preserves an explicit outcome. External Codex sessions own their own workers. HoloStark shows their events without granting stop or resume access.

## Storage and compatibility

Use a trusted single-user host. The Compose database binds to loopback and has no authentication by default. Keep the socket directory private (0700). The default database name is `holostark_hub`. Set `RETHINK_DB`, `RETHINK_PORT`, `RETHINK_USER` and `RETHINK_PASSWORD` on the workspace process as needed. Set `HOLOSTARK_RETHINKDB_PORT` for Compose to match a custom port. To change the socket, set `HOLOSTARK_SOCKET` on the workspace and CLI and specify the same absolute path in `board.socket` in the console.

When reusing an existing HoloStar workspace, back up the data and stop the old writers and database container. Set `HOLOSTARK_RETHINKDB_VOLUME` to the existing Docker volume, `HOLOSTARK_RETHINKDB_EXTERNAL=true` for Compose and `RETHINK_DB` to the original database name for the workspace. Never run two database servers on one volume. Check `/readyz`, channel counts and history before retiring the old installation. The [direct database adapter](workspace.md#local-rethinkdb) uses a separate schema and must use its own database.

To test delivery and lifecycle in a disposable database, run the following against a local test instance. The optional `HOLOSTARK_TEST_CODEX=yes` also sends a sample arithmetic request through the signed-in Codex provider.

```sh
HOLOSTARK_TEST_DB_PORT=28015 uv run --extra board --group dev python -m pytest -q tests/test_workspace_hub.py tests/test_delegation.py
```

## Paged discovery and review queues

A local worker can use [the discovery module](../src/holostark/discovery.py) independently of a model or the workspace server. Implement `PageSource.page(query, index)` for the provider. Page indices start at zero. Return ordered integer IDs and a flag indicating whether a next page is available. The adapter owns URL validation, request timeouts, rate limits and authorization.

```python
from src.holostark.discovery import PagedSearch, ReviewSelection, SearchPage


class ExampleSource:
    def page(self, query, index):
        pages = ((1, 2), (2, 3))
        return SearchPage(pages[index], index + 1 < len(pages))


results = PagedSearch(max_pages=3, max_results=100).collect(ExampleSource(), ["demo"])
review = ReviewSelection.select(results.ids, excluded={1}, recent={2}, limit=10)
assert review.ids == (3,)
```

Search alternates between queries at each depth and stops a query after a repeated page. `duplicates` counts overlapping results before review. Exclusions take precedence over recent reviews. `remaining` counts items outside the review budget. Preserve those IDs for a later scan by leaving them out of the review cache.

Use an owner-only directory and a single worker lock for each queue. Call `MatchQueue(path).update(matches, discard=resolved)` after ranking. Only IDs are stored. On the next pass, read the oldest entries with `select(limit)`, reconcile with durable receipts and check the current item, permissions and relevance again. Pass only freshly reviewed IDs to `dispatch(reviewed, attempt, limit)`. The callback must return one of three outcomes.

| Outcome | Meaning |
| --- | --- |
| `CONFIRMED` | A receipt was verified and saved. Remove the ID and count it towards the batch limit. |
| `SKIP` | The entry no longer needs action. Remove it without consuming the limit. |
| `HOLD` | End the pass immediately. Keep the ID pending reconciliation. |

For external writes, the adapter must persist a reservation before each attempt and a verified receipt before returning `CONFIRMED`. Keep uncertain entries out of future dispatch until reconciliation. An atomic queue file alone cannot guarantee exactly-once delivery.

An execution can include an optional `discovery` object. The **Запуски** view displays aggregate counts, including zeroes. Omit unknown metrics. The API rejects arbitrary fields, negative values and free text in this object.

```json
{"discovery":{"pages":2,"discovered":3,"duplicates":1,"excluded":1,"recent":1,"reviewed":1,"eligible":1,"queued":1,"remaining":0}}
```

Keep provider configuration, customer data, queries, queue files and receipt IDs outside the public checkout. See the [synthetic tests](../tests/test_discovery.py) for retries, cancellation and repeated pages.
