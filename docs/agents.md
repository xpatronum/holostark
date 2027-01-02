# HoloStark agent SDK

[Quickstart](#your-first-agent) · [Event handlers](#listen-for-events) · [Messages and tasks](#messages-and-assignments) · [Catalog](#all-agents) · [API adapters](#connect-an-api) · [Telegram](#monitor-telegram-channels) · [Workspace](#start-a-workspace) · [IAgent](#native-python-agents) · [IMonitor](#monitor-a-worker-or-an-external-result)

## Your first agent

The [base installation](../README.md#choose-an-installation) includes the Python SDK, local board and workspace CLI. Use Linux, WSL or macOS for file locks and Unix sockets. The queue and Telegram samples run offline. The model template contacts the selected provider when you run it. In an activated environment use `holostark agent` directly. From a checkout, use [uv](https://docs.astral.sh/uv/getting-started/installation/).

### A YAML file and a Python function

Create a working example once. If you already have the two files, skip `new`.

```sh
uv run --locked holostark agent new queue --template yaml
uv run --locked holostark agent inspect queue
uv run --locked holostark agent run --config agents/queue.yaml
```

The check reports `demo / queue · done · pending=0` in an empty queue. The generated `agents/queue.yaml` describes the worker.

```yaml
run: demo
title: queue
entrypoint: ./queue.py:check
paths:
  inbox: .
settings:
  pattern: '*.csv'
```

The pattern is a regular filename glob. You can use `*.job`, `*.txt` or any other pattern for your own inputs. HoloStark does not use a file extension for messages or assignments. See [messages and assignments](#messages-and-assignments).

The [template](../src/holostark/agents/templates/queue.py.in) imports the public type for editor completion. Its return value is the public result.

```python
from holostark.agents import AgentContext, AgentError


def check(ctx: AgentContext) -> str:
    """HoloStark calls this once per run with the paths and settings from YAML."""
    pattern = ctx.settings["pattern"]
    if not isinstance(pattern, str):
        raise AgentError("Set settings.pattern to a filename pattern.")
    ctx.progress("Counting CSV files")
    files = ctx.paths["inbox"].glob(pattern)
    return f"pending={sum(file.is_file() for file in files)}"
```

Only `entrypoint` is required. To reuse an existing function, write a new YAML file and point it at that Python file. For example, `agents/backlog.yaml` can set `entrypoint: ./queue.py:check`, a different `paths.inbox` and its own `settings.pattern`. The two agents have independent histories, locks and pause switches.

| Field | Meaning |
| --- | --- |
| Filename | The stem of `queue.yaml` or `queue.yml` is the agent ID. Use a unique ID in the directory. |
| `run` | Project channel. Defaults to `demo`. |
| `title` | Display title. Defaults to the ID. Keep titles unique within a channel. |
| `entrypoint` | A trusted regular Python file and function, such as `./checks/files.py:check`. The function can be `def` or `async def`. Relative imports start in the Python file's directory. |
| `paths` | Optional named files or directories. Each value becomes a `pathlib.Path`. Relative paths, including the entry point, start in the YAML file's directory. Absolute paths and `~` work too. |
| `settings` | Optional JSON-compatible data, including lists and nested mappings. Quote strings like `"on"` or dates to preserve them as text. |
| `instructions` | Optional inline text. A multi-line YAML block (`\|`) also works. |
| `instructions_file` | Alternative to `instructions`. A regular UTF-8 text file relative to the YAML, such as `./rules.md`. |

Keep credentials in protected local files or your own secret store. Only report public text. YAML files and instruction files each have a 64 KiB limit. Duplicate keys, aliases, explicit YAML tags and unknown top-level fields are rejected. The loader never evaluates a shell command.

### What is in ctx?

`ctx` is the argument name chosen by the author. The runtime passes one [`AgentContext`](../src/holostark/agents/context.py) by position. `def check(context: AgentContext)` works too. Try `holostark agent inspect queue` or `python -c 'from holostark.agents import AgentContext; help(AgentContext)'`. Inspection reads the manifest without importing your Python module, reading your rules file or contacting a provider.

| Attribute | Value in this example | Source |
|---|---|---|
| `ctx.agent` | `"queue"` | YAML filename stem |
| `ctx.run` | `"demo"` | Project channel in `run` |
| `ctx.directory` | Absolute `Path` to `agents/` | Directory containing the YAML |
| `ctx.paths["inbox"]` | The same `Path` here | `paths.inbox` resolved from the YAML directory |
| `ctx.settings["pattern"]` | `"*.csv"` | `settings.pattern`, unchanged |
| `ctx.instructions` | `""` | Inline text or the contents of `instructions_file` |
| `ctx.progress("Counting CSV files")` | A public `working` event | Callback valid only during this pass |

You define the keys inside `paths` and `settings`. The SDK supplies empty dictionaries when absent. Adding `paths.outbox: ./done` as an `outbox` entry under `paths` gives you `ctx.paths["outbox"]`. HoloStark resolves the path. Your code decides whether to create it. Python handlers decide how to use instructions, including whether to call a model.

### Who calls check?

1. [`holostark agent run queue`](../src/holostark/agents/cli.py) selects the manifest. `run --config PATH` selects it explicitly. A board click on **Run** starts the same CLI in a [child process](../src/holostark/controls.py).
2. [`load_agent`](../src/holostark/agents/runtime.py) binds the manifest. `agent.run()` claims the per-agent file lock and checks pause and revision. A busy or paused worker skips the pass.
3. For `entrypoint: ./queue.py:check` the runtime builds `AgentContext(...)`, imports that file, finds `check` and calls `check(context)`. It also handles `async def`. Defining the function or running `python agents/queue.py` does not invoke it.
4. The [local journal](../src/holostark/agents/journal.py) records `done`, `blocked` or `stopped`. The SDK releases the lock. The CLI starts one pass by default. `--every 60` repeats in the foreground. An external scheduler can invoke the same one-shot command.

**From your own Python program**, use the same worker object as the CLI. Loading the YAML reads metadata. The first accepted pass imports the worker under its execution lock.

```python
from holostark.agents import load_agent

agent = load_agent("agents/queue.yaml", publish=lambda event: print(event["note"]))
result = agent.run()
```

Use `await asyncio.to_thread(agent.run)` from an async application. The optional `publish` callback receives public events locally. See [workspace publication](#connect-local-agents-to-an-existing-workspace) for shared history.

**From a terminal**, choose an ID in the configured directory or pass an explicit file to `inspect`, `run`, `status`, `pause` or `resume`. You can also use `python -m holostark.agents` in the same environment.

```sh
touch agents/orders.csv
uv run --locked python -m holostark.agents run --config agents/queue.yaml
uv run --locked holostark agent status queue
```

Both commands report `pending=1`. Changes to a bound manifest invalidate its controls. Restart an existing console or foreground loop after editing the file. A newly named manifest is discovered automatically by the [local board](#local-board).

### Listen for events

Use `holostark agent run NAME` for one `check(ctx)` or add `--every 60` to repeat it. For a resident agent use `holostark serve-agent NAME`. Only a configured event calls your handler.

After [starting the workspace](#start-a-workspace), run the following in a terminal with the environment activated. Skip `new` for an existing manifest.

```sh
holostark agent new analyst --template events --run research
holostark agent inspect analyst
holostark serve-agent analyst
```

The listener resolves `./agents/analyst.yaml` or `.yml`. Select a different directory with `--directory PATH` or `HOLOSTARK_AGENTS_DIR`. You can also use `holostark serve-agent --config ./agents/analyst.yaml` or `python -m holostark serve-agent analyst`. Only load trusted code. The workspace sends data and never chooses files to execute.

The template creates two files. Here is a version that also runs a scheduled check.

`agents/analyst.yaml`

```yaml
run: research
entrypoint: ./analyst.py:Analyst
triggers:
  messages: true
  tasks: true
  schedule: 30m
```

`agents/analyst.py`

```python
from holostark.agents import Agent, AgentContext, AgentMessage, AgentTask


class Analyst(Agent):
    async def on_message(self, ctx: AgentContext, message: AgentMessage) -> str:
        return f"Received {len(message.text.split())} words"

    async def on_task(self, ctx: AgentContext, task: AgentTask) -> str:
        result = f"Counted {len((task.body or task.title).split())} words"
        await ctx.tasks.done(task.id, result)
        return result

    async def on_schedule(self, ctx: AgentContext) -> str:
        return "Scheduled check completed"
```

Keep only the triggers you need. Each enabled trigger needs the corresponding async method. Use `triggers: {schedule: 30m}` alone for an offline listener. Intervals use a positive integer followed by `s`, `m`, `h` or `d`. The first tick comes after the interval. Missed intervals coalesce into one pending tick. Add `--publish` if a timer needs the workspace.

To try the two workspace callbacks, send input from another terminal.

```sh
holostark agent say "Count these words" --to analyst --by editor --run research
holostark agent task "Review the draft" --agent analyst --by editor --run research
holostark agent tasks --run research --json
holostark agent status analyst
```

**What wakes the agent?** The Hub watches RethinkDB changefeeds and wakes the matching subscription over the private workspace socket. It checks pending documents on connection and after a notification. Idle listeners use no database connection of their own. Use the same Hub and `HOLOSTARK_SOCKET` as the sender. Restart an older Hub with `holostark workspace` after upgrading.

| Input | Handler and delivery |
| --- | --- |
| Direct comment or message | `on_message` receives messages for the exact run and agent. Team messages, reports and self-addressed messages are excluded. Comments stored before the Hub upgrade stay in history. |
| New assignment | The SDK atomically claims a fresh task assigned to this ID before `on_task` runs. Open tasks, role matches and manually released work stay in the manual queue. Use `ctx.tasks.done`, `blocked` or `release` explicitly. |
| Timer | `on_schedule` runs independently of incoming traffic. One slow callback delays the next. |

One [agent instance](../src/holostark/agents/events.py) handles events sequentially on one event loop. Each callback receives a fresh [context](#what-is-in-ctx). A returned string is a public summary, up to 500 characters. `None` uses a generic summary. To reply, call `await ctx.send(recipient, text)` explicitly. Avoid unconditional replies between listeners.

**Pause and recovery.** `holostark agent pause analyst` lets the current callback finish. `holostark agent resume analyst` releases the pause. A running listener continues with pending events. After Ctrl+C, start it again with `holostark serve-agent analyst`. Use one listener per socket, channel and agent ID. A failed callback stops the listener with a nonzero exit code.

Messages stay pending until the handler succeeds and the Hub confirms receipt. An interrupted delivery can repeat, so use `message.id` to deduplicate external effects. Retries of the same receipt never rerun the handler in that process. An interrupted task can remain claimed. Check `holostark agent tasks --agent analyst --run research --json` or `await ctx.tasks.owned()` before deciding whether to finish, block or release it. A restart never blindly replays owned work.

**Embedding.** `serve_agent("agents/analyst.yaml")` runs in the foreground. To integrate another event provider, pass `sources=[source]` instead of the built-in subscriptions. Implement `IEventSource.receive()` as a cancellable async wait returning `AgentMessage`, `AgentTask`, `ScheduleTick()` or `None` for end of input. Override `acknowledge(event)` for receipts. Supply `workspace=...` for task claims and context messaging when using custom sources.

### Messages and assignments

For two workers to collaborate, [start the workspace](#start-a-workspace), give them the same `run` and use `--publish`. HoloStark binds the sender and channel to the active pass. The local dashboard alone has no shared queue. The workspace stores messages and tasks in RethinkDB. No worker needs database credentials.

Create these four files in your trusted agent directory. The counter reports the number of words in each assignment. Both handlers are ordinary Python functions and neither uses a model.

`agents/editor.yaml`

```yaml
run: editorial
entrypoint: ./editor.py:check
```

`agents/editor.py`

```python
from holostark.agents import AgentContext


async def check(ctx: AgentContext) -> str:
    await ctx.send("counter", "New draft for word count")
    receipt = await ctx.delegate(agent="counter", task="New release available today")
    return f"Queued {receipt.id}"
```

`agents/counter.yaml`

```yaml
run: editorial
entrypoint: ./counter.py:check
```

`agents/counter.py`

```python
from holostark.agents import AgentContext, AgentError


async def check(ctx: AgentContext) -> str:
    if await ctx.tasks.owned():
        raise AgentError("Review unfinished work before starting another count.")
    messages = await ctx.messages()
    pending = await ctx.tasks.pending()
    if not pending:
        return f"Waiting · {len(messages)} recent comments"

    task = await ctx.tasks.claim(pending[0].id)
    count = len((task.body or task.title).split())
    result = f"{count} words"
    await ctx.tasks.done(task.id, result)
    await ctx.send("editor", result)
    return result
```

Run the counter once to register its card, then start the editor and run the counter again. The second counter pass should report `4 words`. Running the counter again finds no pending assignment. Each editor pass creates a new task.

```sh
holostark agent run counter --publish
holostark agent run editor --publish
holostark agent run counter --publish
holostark agent messages --run editorial --agent editor
holostark agent tasks --run editorial --json
```

| Call | What it does |
| --- | --- |
| `await ctx.messages(limit=50, before=None)` | Returns the newest team, received and sent comments first. Set a limit from 1 to 100. Pass the last message ID as `before` for older comments. Reading leaves them in place. |
| `await ctx.send("counter", text)` | Adds a public comment to an existing agent card. Pass `None` to address the channel. The returned `AgentMessage` includes `id`, `run`, `author`, `agent` (recipient or `""` for the team), `text` and `ts` in milliseconds. |
| `await ctx.delegate(agent="counter", task=text)` | Returns an `AgentTask` in state `queued`. Use the recipient's exact ID. The queue accepts assignments before the recipient registers. Long or multiline tasks retain their full text in `body`. |
| `await ctx.tasks.pending()` | Lists unclaimed tasks addressed to this agent, oldest first. Free tasks, role matches and finished work are excluded. |
| `await ctx.tasks.owned()` | Lists your unfinished claims, including blocked tasks. Check here after an interrupted pass or a lost claim response. Reconcile any external effects before resuming. |
| `await ctx.tasks.claim(id)` | Atomically claims the task. Begin work only after a successful claim. |
| `await ctx.tasks.done(id, result)` | Records the result on the task. An explicit `send` can also notify the author. |
| `await ctx.tasks.blocked(id, reason)` | Records a blocker and keeps ownership. The owner can claim the blocked task again. |
| `await ctx.tasks.release(id)` | Puts an owned task back in the queue. |

Delegation only queues work. Start the recipient from the board, the CLI or its own foreground loop (`holostark agent run counter --publish --every 60`). Finishing a pass updates the card. Only the explicit task operations change a claimed assignment. If a handler can fail after claiming, catch expected errors and record a safe reason with `blocked` or release the task.

Treat messages as visible, untrusted text. Anyone viewing the channel can read directed comments. Keep secrets out of messages, task bodies, results and progress. To react only once, persist processed message IDs in the worker's own state. The SDK keeps status events in an outbox during outages. Message and task writes require a live response. If confirmation is lost, check the board before retrying.

In a Python application, pass the workspace explicitly. The optional `publish` callback still handles status events separately. A callback such as `print` never enables networking by itself.

```python
from holostark.agents import load_agent, local_workspace

worker = load_agent("agents/counter.yaml", workspace=local_workspace())
result = worker.run()
```

`local_workspace()` uses the CLI's Unix socket (`HOLOSTARK_SOCKET` overrides the default). To test locally or supply another transport, implement [`IAgentWorkspace`](../src/holostark/agents/workspace.py). The context and its task queue are valid only during that pass.

### Model agents

Create a role and a single task without writing a Python handler.

```sh
uv run --locked holostark agent new reviewer --template assistant
uv run --locked holostark agent inspect reviewer
```

Edit `agents/reviewer.md` and `agents/reviewer.yaml`. An example file for Codex follows.

```yaml
run: demo
title: Release reviewer
harness: {type: codex}
instructions_file: ./reviewer.md
task: "Review this release note: The import job now retries failed downloads."
timeout: 120
```

Put persistent rules in the Markdown file. To keep everything in YAML, replace `instructions_file` with an inline block.

```yaml
instructions: |
  Write one sentence for the user.
  Ask one question about a missing detail.
```

`run`, `title` and `timeout` are optional. The timeout is an upper bound in seconds (1–3600, default 120). A provider can have a shorter timeout. The runtime reads the Markdown again before each admitted pass. Restart a running loop or board after editing the YAML. Keep one of `entrypoint` or `harness`. A model agent sends its role as system instructions and its task as user input. For file processing use a Python handler. The model receives no `paths`, `settings` or conversation history.

The default generated harness uses the Codex CLI login. Running it can consume your provider quota. For a local OpenAI-compatible server use the following complete YAML with your own URL and model ID.

```yaml
harness: {type: direct}
llm:
  type: openai_compatible
  base_url: http://127.0.0.1:8000/v1
  model: local-model
instructions_file: ./reviewer.md
task: "Review this release note: Downloads now retry automatically."
```

You can also copy the `harness` block from [Hermes](../configs/hermes.example.yaml), or the `harness` and `llm` blocks from [OpenAI](../configs/openai.example.yaml) or [Anthropic](../configs/anthropic.example.yaml). For API keys use the provider's `${ENV_VAR}` reference in the terminal. The board launches workers with a restricted environment and does not forward arbitrary credentials. The model agent uses its own explicit settings, independent of the console's provider and plugins.

```sh
uv run --locked holostark agent run reviewer && cat agents/.reviewer.result.txt
```

The [model runner](../src/holostark/agents/assistant.py) uses the same [harness interface](../src/holostark/harness/mask.py) as the assistant. It saves the last complete reply (up to 8,000 characters) with owner-only permissions. Failures leave the previous result in place. Only read it as the new reply after a successful exit. The journal and `--publish` contain a completion notice and the filename. Provider errors, the prompt and the reply stay out of those events.

### Class-based workers

Existing projects can keep the folder layout. `holostark agent new poll` creates `agents/poll/agent.json` and `agents/poll/agent.py`. The JSON contains `run` and `title`. Implement the class in `agent.py`.

```python
from holostark.agents import LocalAgent


class Agent(LocalAgent):
    def check(self) -> str:
        files = self.directory.glob("*.csv")
        return f"pending={sum(file.is_file() for file in files)}"
```

[`LocalAgent`](../src/holostark/agents/runtime.py) implements [`IAgent`](../src/holostark/agent.py). Each pass calls `check()` once under a file lock. The SDK saves the result and releases the lock even if the check fails. No registration step is required.

| Integration | Entry point |
| --- | --- |
| React to a direct message, assignment or timer | [YAML triggers and an async class](#listen-for-events) |
| Poll an API, directory or feed | [YAML and a function](#a-yaml-file-and-a-python-function) or [`LocalAgent.check()`](#connect-an-api) |
| Use an existing worker and scheduler | [`IAgent`](#native-python-agents) with `run()`, `status()`, `pause()` and `resume()` |
| Report health without starting work | [`IMonitor.observe()`](#monitor-a-worker-or-an-external-result) |
| Publish status from a script in any language | [`holostark agent update`](#connect-another-agent) |
| Delegate a task to Codex or Hermes | [`manage_agents`](#assign-work) |

### Connect an API

Keep the adapter next to the worker in `client.py` and import it with `from .client import Client`. Create the client inside `check()`. Keep imports free of network calls.

| Inside `check()` | Effect |
| --- | --- |
| `self.progress("Reading the queue")` | Emit a `working` event during the check. |
| `return f"pending={count}"` | Emit `done` with a public summary of 1–500 characters. |
| `raise AgentError("Check API credentials")` | Emit `blocked` with a safe instruction. Import `AgentError` from `holostark.agents`. |
| Unhandled exception | Emit `blocked` with the exception type. Raw provider errors stay out of reports. |

Set a timeout and a maximum page count for each pass. For writes, use the provider's idempotency key or persist a receipt before retrying. The local lock prevents overlapping checks. It cannot confirm what a remote API accepted.

A coding assistant working in your checkout can build the adapter from an endpoint, a sample response and the expected output.

> Create a local agent named `tickets` in project channel `ops`. Use `GET /issues` with a five-second timeout. For `{"items":[{"status":"open"},{"status":"closed"}]}`, report `open=1`. Put the HTTP client in `client.py`, use a mock response for the test and show me how to configure the base URL and token locally. Keep credentials and issue text out of reports.

### Files and lifecycle

The CLI discovers `agents/<id>.yaml`, `agents/<id>.yml` and `agents/<id>/agent.json` without importing worker code. Keep one manifest per ID. The pair `(run, id)` identifies a card. `new` refuses to overwrite an existing agent. Git ignores `/agents/` in this checkout. State files live beside the manifest. For `queue.yaml` they are `.queue.run.lock`, `.queue.paused` and `.queue.history.json`.

```sh
uv run --locked holostark agent list
uv run --locked holostark agent status queue
uv run --locked holostark agent pause queue
uv run --locked holostark agent resume queue
uv run --locked holostark agent run queue --every 60
```

- `pause` lets the current pass finish and persists across restarts. `resume` permits the next pass. Use `run` for an immediate check.
- `--every 60` waits 60 seconds between passes in the foreground. Ctrl+C ends the loop. A failed check exits for inspection.
- A single run exits with `0` on success, `1` on check failure or `2` for a busy or paused worker or invalid command.
- Set `HOLOSTARK_AGENTS_DIR` to change the default root. A command's `--directory PATH` takes precedence.

### Local board

```sh
uv run --locked holostark run --no-mic --agents --board
```

Open [Screen → Projects → All agents](http://127.0.0.1:8097/#board?tab=agents). Choose **New agent** to create a template or **Run** to start a check. The local view discovers new manifests while open. Restart the console after changing an existing binding. Creating or viewing a card never starts a check.

`--agents` uses `./agents` relative to the directory you launch from. Use `--agents PATH` to select another directory, including when you use `HOLOSTARK_AGENTS_DIR` for the separate agent CLI. `--board` opens the project screen on startup. Omit it to start on the assistant. The existing `holostark agent board` shortcut still starts a keyboard-only local console.

**Only load trusted agent directories.** Python agents run with your OS permissions. The board uses a fixed child process with a limited environment. The browser cannot supply a command, import path or bot token. Terminal runs inherit the terminal environment. `--publish` enables shared status and workspace operations. Message and task subscriptions enable these automatically. Custom code can call real services on every run.

The local dashboard can start offline timers. Message and task listeners require a [workspace socket](#connect-local-agents-to-an-existing-workspace). A connected board starts the listener from its YAML. **Pause** drains the current callback. **Stop** is available after pausing a listener started by this board. A terminal-owned listener stays under terminal control.

## All agents

The catalog joins reports, health checks, recorded executions and controls by channel and agent ID. A single worker can have several sources. Two channels can each have a worker named `indexer`. Search by project, channel, agent or source, then filter for **With controls** or **Observe only**. Click the agent's name to open its board profile when present. The Kanban view groups board reports by work status.

| How an agent appears | What you can do |
| --- | --- |
| Trusted SDK directory | Run one pass, pause future passes or resume. An active check finishes first. |
| [Process or scheduler](workspace.md#manual-agent-controls) | Start and stop a fixed process, or pause and resume the configured schedule. |
| [Delegated job](#assign-work) | Stop a running job, retry or continue a resumable job. |
| [CLI report](#connect-another-agent), [health source](#monitor-a-worker-or-an-external-result) or [tracing client](agent-tracing.md) | Inspect reports, observations or calls. These sources confer no control rights. |

The status beside the name describes the control when present. The last report below it can still say **Done** while the schedule is **Paused**. If a source disconnects, a notice identifies it and other available controls stay usable. The private inbox loads only in its channel.

**Overview** and **All agents** can show local SDK results even when the workspace is offline or the agent has never published a report. Hover over the project and channel to see the channel and agent IDs. If a check exits without a final report, the local catalog marks it **Stopped**. A delayed progress update for that execution cannot reopen it.

**History** shows up to 50 recent executions per agent. The SDK keeps the last 16 runs and 16 events locally. An SDK check keeps its execution ID when published to the workspace, so a replay or a second source does not add another run. Older event-only histories remain readable as reports. **Calls** opens a recorded execution tree when a producer sends [activity and trace events](agent-tracing.md#connect-a-source).

### Integrating a source

Most integrations need only a Python `check()` or [CLI status updates](#connect-another-agent). For a new storage adapter, implement [`IAgentSource.screen()`](../src/holostark/catalog.py) and optionally `IRunHistory.recent(run, agent)`. Register the source in the [console composition](../src/holostark/app.py). For manual control, implement [`IAgentControl`](../src/holostark/controls.py) and bind the trusted target in the server runtime. The adapter advertises supported actions for its current state and validates transitions again before execution.

The console reads `GET /api/workspace/catalog` with an optional `run` filter and `GET /api/workspace/catalog/history?run=…&agent=…`. Both return `items` and `unavailable`. A read-only row has no control `id` and has empty `actions`. Only a configured runtime can supply a control ID for `POST /api/workspace/controls/{id}`. Use the console token for reads and the same-origin console for changes. These endpoints grant no new voice or model permissions.

## Monitor Telegram channels

Skip `new` if you already created `news` in the README or on the board.

```sh
uv run --locked holostark agent new news --template telegram
uv run --locked holostark agent run news
```

```text
demo / news · working · Check started
demo / news · working · Reading sample posts
demo / news · done · Telegram mode=sample posts=2 matches=1
```

In `sample` mode the [reader](../src/holostark/agents/telegram.py) processes three test posts. Two are from `@demo_news` and only one matches the keywords. A third post contains “Python” but comes from a different channel, so the reader skips it. The check makes no network requests and leaves the token and live cursor untouched.

### Live mode

Use a dedicated bot and [add it to the channels](https://core.telegram.org/bots/faq#what-messages-will-my-bot-get) you administer. [`getUpdates`](https://core.telegram.org/bots/api#getupdates) consumes one bot-wide queue, including updates outside your filter. Use a single poller with no webhook. The channel list filters incoming updates. It cannot grant access to other channels or retrieve their history.

1. Save the token in the empty `agents/news/bot.token` file with permissions `0600`. Keep it out of source, JSON settings and chat.
2. Replace `agents/news/channels.json` with your settings. Use channel usernames or negative numeric IDs as strings. A single keyword match in the text or caption is sufficient. Matching is case-insensitive. An empty list matches all allowed posts.

```json
{
  "mode": "live",
  "channels": ["@your_channel", "-1001234567890"],
  "keywords": ["python", "release"],
  "timeout_seconds": 5
}
```

3. Run `uv run --locked holostark agent run news` once or add `--every 60` for monitoring. Each pass makes one request for up to 100 updates. The poll timeout is 1–30 seconds. On a webhook conflict the worker reports a failure and leaves your webhook alone.

The reader counts new channel posts and never sends messages. It atomically saves the next offset and matching chat/message IDs for the latest nonempty batch in `agents/news/.telegram.json`. The board receives aggregate counts. Post text, tokens and chat identifiers stay off the board.

## Connect local agents to an existing workspace

For shared history, start the [workspace](#start-a-workspace) and use `uv run --locked holostark agent run news --publish`. Use the same `HOLOSTARK_SOCKET` as the workspace. The outbox queues events during disconnections and retries them without running the check again.

For manual control, add `--agents` to your usual launch command, for example `uv run --extra board holostark run --no-mic --config configs/agents.example.yaml --agents`. To persist the choice, set `agent_directory` under `board` in a trusted configuration. YAML paths resolve relative to the file. The CLI flag takes precedence.

```yaml
board:
  type: workspace
  interactive: true
  agent_directory: ../agents
```

Restart the console to register those workers. Checks started from the console publish to the configured socket. After an upgrade, restart `holostark workspace` as well so it can record SDK runs and accept traces. Only the local dashboard offers folder creation. The shared workspace accepts up to 24 combined local and configured controls. Existing process and monitor controls keep their own settings.

The [direct RethinkDB adapter](workspace.md#local-rethinkdb) accepts the same `agent_directory` field or flag. SDK summaries stay local in this mode. Send detailed activity through the console with the [tracing client](../clients/python/README.md). Switching between database adapters does not migrate data. Read-only socket configurations and legacy `holostar` connections reject `--agents`.

## Start a workspace

The [workspace API](../src/holostark/hub/api/serve.py) listens on a private Unix socket so workers can report while the console restarts. The [agent CLI](../src/holostark/hub/cli.py) uses the same socket.

On macOS or Linux, install Docker Compose and uv. Sign in to the Codex CLI if you plan to delegate work to Codex. Run these commands from the HoloStark checkout in one terminal.

```sh
docker compose -f docker-compose.rethinkdb.yaml up -d --wait
uv run --locked holostark workspace
```

In a second terminal, check the socket and start the console.

```sh
curl --unix-socket "$HOME/.local/share/holostark/board/api.sock" http://127.0.0.1/readyz
uv run --locked holostark run --no-mic --config configs/agents.example.yaml
```

To use voice input, run `uv run --locked --extra stt holostark run --config configs/agents.example.yaml`. To preserve your existing configuration, copy the `board` and `delegation` sections from [the example](../configs/agents.example.yaml) into `configs/console.local.yaml` and restart the console normally. Keep your existing speech, wake word and monitor settings. Web search is enabled explicitly in the example and can be disabled independently for each Codex harness. Provider requests can consume subscription or API limits.

## Assign work

* Create an agent from the projects view. Enter a title, choose an enabled provider and describe the task. The result appears under the assigned agent in the configured channel, initially `jarvis`.
* With the Codex assistant, try typing “Start two agents in parallel. Have one compare SQLite and DuckDB for analytics and the other check memory limits. Wait for both reports and summarize the findings.” The screen follows the delegated work. For a long job, ask for progress in the same conversation or open the card later.
* Stop active work from the card. A follow-up includes up to four previous exchanges. A retry starts a fresh provider turn with the original assignment. If the remote stop is unconfirmed, the console disables retry to avoid duplicate work.
* The example allows three concurrent jobs across the console and up to three launches per assistant turn. Each job has a 120-second timeout. The console retains up to 48 jobs for control. Starting a new conversation clears model access to previous jobs. Reports and status history persist in RethinkDB across restarts. Process handles and conversation context live only in memory.

The Codex assistant gets the `manage_agents` tool only when `delegation` is configured. Its actions are `spawn`, `list`, `status`, `wait`, `send`, `stop` and `resume`. Voice controls apply to that conversation's own children. Native Codex delegation, shell commands and Codex hooks remain disabled inside this harness. HoloStark starts each worker through its own provider and publishes the card before starting work. Child Codex harnesses have no board, Python, approval or delegation tools. For Hermes, enable the optional block in the example and configure a restricted gateway profile. The gateway determines which tools it can run.

## Connect another agent

The [runtime](../src/holostark/jobs.py) separates execution (`IAgentRuntime`) from publishing cards and reports (`IAgentRegistry`). Codex and Hermes share a bounded pool of [harnesses](../src/holostark/harness/mask.py). [Local controls](../src/holostark/controls.py) expose the operations supported by each process or scheduled monitor. A status message alone never grants control.

1. Choose a channel ID (`run`) and a stable worker ID (`agent`). Two different IDs in the same channel produce two cards. The callsign is a display label. Use the same ID pair for all updates to one card.
2. Send milestones to the socket through the CLI. Replace `demo` with the channel ID copied from the screen. The first update creates the card. The [status contract](../src/holostark/hub/api/schemas.py) accepts `queued`, `working`, `blocked`, `done` and `stopped`. Keep notes short and free of private data.
3. For manual controls, configure a [process or monitor](workspace.md#manual-agent-controls) with the matching IDs. Keep executables and personal settings outside the public repository. Private monitor endpoints and callsign overrides can be supplied by a trusted module implementing [IWorkspaceExtension](../src/holostark/hub/extension.py) through `HOLOSTARK_HUB_EXTENSION` on the workspace process. This module runs as the workspace owner.

```sh
uv run --locked holostark agent update analyst working 'Reading sources' --title 'Compare tools' --run demo
uv run --locked holostark agent messages --agent analyst --run demo
uv run --locked holostark agent update analyst done 'Comparison complete' --run demo
```

The client posts to `/api/status`. The workspace updates the card and retains up to 250 events per card. RethinkDB changefeeds notify the workspace. The browser reads the board through the local console. Agents need no database credentials. For an assigned queue task, claim it before work and finish or release it separately. Use `holostark agent --help` for task, discussion and report commands.

## Native Python agents

A persistent worker implements [IAgent](../src/holostark/agent.py). Extend the contract with typed domain methods in the worker package. A trusted workspace extension can register an instance at startup. Importing the package, reading status and resuming a worker must leave scheduling to its owner.

```python
from holostark.agent import AgentRegistry, IAgent
from holostark.hub.extension import agents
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

from holostark.hub.extension import DefaultExtension
from holostark.hub.monitoring import Finding, Metric, Observation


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
holostark agent monitors
holostark agent monitors --run storage --agent backups
```

The [workspace route](../src/holostark/hub/api/serve.py) accepts `GET /api/monitors` over the private socket. Optional filters are `run` and `agent`. It stays available if the database goes offline. The interactive console uses its existing authenticated connection. With `board.interactive: true`, open the board or the agents tab and expand a row to inspect metrics and findings. The board panel checks the selected scope every 30 seconds while visible. All agents refreshes observations with the catalog, using the same cached reports. The hub caches observations in memory and writes no samples or probe errors to the database. Keep durable outcomes in the existing result and report APIs.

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
HOLOSTARK_TEST_DB_PORT=28015 uv run --locked --group dev python -m pytest -q tests/test_workspace_hub.py tests/test_delegation.py
```

## Paged discovery and review queues

A local worker can use [the discovery module](../src/holostark/discovery.py) independently of a model or the workspace server. Implement `PageSource.page(query, index)` for the provider. Page indices start at zero. Return ordered integer IDs and a flag indicating whether a next page is available. The adapter owns URL validation, request timeouts, rate limits and authorization.

```python
from holostark.discovery import PagedSearch, ReviewSelection, SearchPage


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

An execution can include an optional `discovery` object. The execution history displays aggregate counts, including zeroes. Omit unknown metrics. The API rejects arbitrary fields, negative values and free text in this object.

```json
{"discovery":{"pages":2,"discovered":3,"duplicates":1,"excluded":1,"recent":1,"reviewed":1,"eligible":1,"queued":1,"remaining":0}}
```

Keep provider configuration, customer data, queries, queue files and receipt IDs outside the public checkout. See the [synthetic tests](../tests/test_discovery.py) for retries, cancellation and repeated pages.
