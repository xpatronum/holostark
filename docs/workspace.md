# HoloStark workspace

Select **Screen** (**Экран**) or open `/#board` for a standalone board. **EN / RU** is at the bottom of its sidebar. A direct visit opens the project feed without a voice connection. Entering from the assistant stops microphone input and playback. Use browser history to return to a conversation or open `/#voice` separately. Older `/#workspace` bookmarks still work.

For the bundled workspace, start with [agents and channels](agents.md). The [direct RethinkDB adapter](#local-rethinkdb) below is a separate storage option.

## Live Status

The native RethinkDB workspace includes [Live Status](live-status.md) in the overview and agents views. It uses the same workspace snapshot. An optional project plan reads `docs/roadmap.json` in a directory mapped by `board.live_projects`. See the [example config](../configs/rethinkdb.example.yaml), the [panel preview](live-status/panel.png) and the [Codex plugin](codex-plugin.md).

## Voice and charts

The project screen shows channels, agents, tasks and history. In the assistant, say “Открой аналитику” to view an interactive Plotly report without a model turn.

Ask Codex “Джарвис, что у нас на доске по статусам?” for an inline status report. Choose **Развернуть** to expand the report. On a successful status read, [Python](../src/holostark/analytics.py) counts tasks and agents by status and project from the same snapshot as the tool. Completion is the share of all tasks marked done. Projects without tasks show a dash. The time above the charts identifies the snapshot. Project cards continue to update independently. Refresh the snapshot with the circular arrow. Choose **Задачи** or **Агенты** and click a bar to focus on a project. The chart covers all channels of the selected project.

The console serves Plotly locally from the installed Python package. The browser fetches manual summaries from `GET /api/board/report` with the page token. The board tool accepts predefined filters. It never accepts SQL, ReQL or scripts. Other harnesses can use the same manual controls or emit a `ScreenReport` event.

## Python charts on request

In a source checkout, build the local image with Docker.

```sh
docker build -t holostark-python:1 sandbox
```

Add `python` under the existing Codex harness in `configs/console.local.yaml`, then restart HoloStark. Leave this key out to disable execution. No database is required. The `--no-board` flag disables the display and this tool.

```yaml
harness:
  type: codex
  python: {timeout: 15}
```

Try “Джарвис, построй график продаж по дням 135, 128, 108, 127, 145. Отметь минимум и посчитай падение.” Then ask “Добавь на тот же график линию плана 120”. Each completed reply keeps its last report. Choose **Отчёт** to inspect the mean, minimum and maximum of each series. The calculation skips missing values and includes zeros.

Choose **Развернуть** under either reply to open its chart and answer at `/#report`. To expand the answer as it streams, include “выведи на экран” in the request. With a workspace connected, switch between **График** and **Сводка доски**.

Both spoken and typed requests can invoke the [Python runner](../src/holostark/python_canvas.py). Each calculation starts a disposable, non-root container with a read-only root filesystem, a 32 MiB temporary directory, no host mounts or external network, one CPU and 512 MiB of memory. Use a trusted local Docker engine and image. The timeout is 2–60 seconds. The console admits one calculation at a time. There is no fallback to Python on the host. The separate Codex web search setting controls lookup of external data.

The worker provides NumPy, pandas, SciPy and Plotly. The model receives printed results and short error messages. Only the validated series, titles, highlights and annotations reach Plotly. A script can assign a line, scatter, bar or pie chart to `fig` and reuse the last chart as `previous`. Limits are 12 series, 5,000 points per series and 256 KiB per result. **Новый диалог** and disconnection clear chart context. The Python runner has no access to agent controls.

## Manual agent controls

**Экран → Проекты → Все агенты** opens the [agent catalog](agents.md#all-agents). For Python SDK workers, add `--agents` to your launch command or set `board.agent_directory`. For a fixed process or an existing scheduler, add an entry to `agent_controls`. The same controls appear in the selected channel and in the matching agent details. Match `run` to the channel and `agent` to the worker's technical ID. The `name` field is the button label. Cards without a control ID remain read-only.

```yaml
board: {type: workspace, interactive: true}
agent_controls:
  qa:
    type: process
    run: demo
    agent: qa
    name: ECHO
    command: ["/absolute/path/to/python", "/absolute/path/to/worker.py"]
  watch:
    type: monitor
    run: operations
    agent: watcher
    name: WATCH
    endpoint: job-monitor
    state_field: job_status
    options_field: flags
    labels: {scan: Scan, alerts: Alerts}
    settings_endpoint: job-settings
    inbox:
      endpoint: job-replies
      channels: {team: Team}
```

* **Запустить / Стоп** runs the fixed argument list from the trusted local configuration as your OS user. This is separate from the Python container. Use a trusted foreground worker that stays attached until completion. HoloStark passes `RUN` and `AGENT_ID`, rejects duplicate starts and stops its own workers on shutdown. The browser can only choose a configured control and action. No command or argument comes from board text, voice or the model.
* **Пауза / Возобновить** requires a compatible scheduler extension. Replace the example identifiers with your service values. The adapter reads `GET /api/board?run=...` and the configured state field, checks the connected agent ID and sends only `run`, `agent` and `action` to the configured local `POST /api/<endpoint>`. A scheduler may finish a running pass before reporting `paused`. Resuming allows the next scheduled run. Closing HoloStark leaves the external scheduler alone.

Only configured workers have buttons. A status report or a database row grants no control. Manual actions require the page token and the local browser origin. A worker's last reported task status can differ from its current process or scheduler state.

### Monitor settings and private replies

Both features are optional. With just `labels`, the card lists enabled flags. Set `settings_endpoint` to enable switches for those boolean keys. Each change sends `run`, `agent`, `key` and `enabled` to `POST /api/<settings_endpoint>`. The service returns the resulting flags. A running pass may already have read its settings.

Open a monitor's channel or choose **Вопросы и ответы** on the overview. Expand the question list, verify the destination and type a response. The console keeps drafts in this tab while refreshing status. Only **Отправить** queues a reply. A paused monitor can display questions. Resume it to send a reply. The queue receipt is separate from delivery confirmation.

For a compatible local service, assign each inbox a unique endpoint ending in `-replies`. The console sends `X-HoloStar-Inbox: 1` and the local origin to that endpoint. `GET` returns a list of records like this one.

```json
{"id":"q1","sender":"QA","subject":"Release","channel":"team","question":"Which build?",
 "received":"2026-03-01T13:00:00Z","updated":"2026-03-01T13:00:00Z","status":"open"}
```

The configured `channels` map supplies destination labels. Use `sender_field` and `subject_field` for alternate source keys. An optional numeric `reference_field` and trusted HTTPS `link_prefix` generate a reference link. Keep question IDs immutable and unique. The console posts only `id` and `answer` (up to 2,000 characters) and expects HTTP 202 with `{"status":"queued"}`. The worker must atomically reject duplicate or obsolete answers, check the recipient and recheck the current question before delivery. Other statuses are `sending`, `sent`, `stale`, `uncertain` and `unavailable`. Review uncertain results directly. The console never retries a write.

## Local RethinkDB

Use this direct adapter for a standalone board with [agent timelines, token usage and questions](agent-tracing.md). For delegated work or external Codex hooks use [the workspace API](agents.md) instead. Keep the two schemas in separate databases.

From a source checkout with Docker Compose and uv, run

```sh
docker compose -f docker-compose.rethinkdb.yaml up -d --wait
uv run --locked holostark run --board --no-mic --config configs/rethinkdb.example.yaml
```

Open [the screen](http://127.0.0.1:8097/#board). This command starts in keyboard mode. To keep your harness settings, put the following section in `configs/console.local.yaml` and run `uv run --locked holostark run --board`. For microphone input, also configure [`voice.stt`](../configs/voice.example.yaml) in that file and use `uv run --locked --extra stt holostark run --board`.

```yaml
board:
  type: rethinkdb
  port: 28015
  database: holostark
  backlog: true
```

The Compose file runs only RethinkDB. It binds the unauthenticated driver port to IPv4 loopback and disables the web admin UI. Use a trusted single-user machine. Local processes can access this database directly. To use a different port, set `HOLOSTARK_RETHINKDB_PORT` for Compose and change `board.port` to match. Use a new database for this schema. HoloStark creates the tables and indexes for messages, runs and traces on first connection. It does not migrate another board.

The named volume `board_data` survives `docker compose -f docker-compose.rethinkdb.yaml down`. Use `up -d --wait` to start it again. While the database is unavailable the voice console stays usable and the board shows its connection status. A shared changefeed invalidates cached snapshots. The browser waits for changes only while the board is visible.

## Using the board

For the direct adapter, open **All projects** to see agents by project and channel. Select **Needs your input** to reply to a question. The [tracing guide](agent-tracing.md) shows how to follow a run, inspect calls and export its event history.

Create a project with **+ Проект**. Every project starts with **Общий**. Select a channel in the sidebar, then use **+ Канал** to add one or the star to favorite the project in your browser. Search with **⌘ K** or **Ctrl K**. A channel link includes its stable `run` identifier.

Use **+ Задача** to add a task and click a card under **Задачи** to change its state. Stale edits are rejected when another writer has modified that task. Use **Обсуждение** to post a message to the channel or address an agent. This stores a message without invoking a model. The discussion shows the latest 100 messages. The event view shows up to 150 recent changes across the workspace, with up to 24 entries per task or agent.

The map shows status reports from connected agents. The assistant can also show launch events for the current conversation. Those events alone do not establish whether an agent is still running.

## Agent access

This HTTP example is for the direct adapter. For `type: workspace`, use the [agent CLI](agents.md#connect-another-agent).

Use **Copy channel ID** (**Скопировать ID канала**) in a channel. A trusted local integration can publish a status and read messages using the same loopback API. Run this example from the project environment after setting `RUN` to the copied value.

```python
import os
import re
import httpx

run = os.environ["RUN"]
with httpx.Client(base_url="http://127.0.0.1:8097", trust_env=False, timeout=10) as client:
    page = client.get("/").raise_for_status().text
    client.headers["x-voice-token"] = re.search('name="voice-token" content="([^"]+)', page)[1]
    client.post("/api/workspace/agents", json={
        "run": run, "agent": "ECHO", "role": "QA",
        "state": "working", "title": "Check the release",
    }).raise_for_status()
    messages = client.get("/api/workspace/messages", params={"run": run}).raise_for_status().json()
    inbox = [m for m in messages if m["agent"] in (None, "ECHO")]
```

Use the same `run` and `agent` for later updates. States are `queued`, `working`, `blocked`, `done` and `stopped`. To reply, submit `run`, `author` and `text` to `POST /api/workspace/messages`. Agent IDs and recipients organize the shared channel. They do not authenticate individual senders or restrict channel visibility. Keep the page token local and fetch it again after restarting the console. Never put it in a URL or a model prompt.

The native [workspace API](../src/holostark/workspace.py) uses fixed operations. Only the [projected reader](../src/holostark/board.py) is available to the Codex tool. Discussion text, notes, full task bodies and event history stay out of its results. The separate `backlog` option controls the [manual review dialog](holostark.md#review-a-question-for-the-backlog) in the assistant.

## Existing HoloStar service

To view an existing workspace, keep `board: {type: holostar, port: 8787}`. This uses the existing API and requires no local database driver. The full board shows projected projects, agents and tasks. The timeline displays up to 250 status changes with timestamps, titles and callsigns. Notes and task bodies are excluded. The default connection is read-only. Monitor settings and replies use the separate capabilities above. Set `backlog: true` for reviewed task submission from the assistant or **+ Задача** on the screen.

To put the browser interface on the console alone, run a compatible workspace API on a private Unix socket and replace the TCP port with its absolute path. The API and its database must remain available. Protect the socket directory with owner-only access. There is no fallback to TCP when a socket is configured.

```yaml
board:
  type: holostar
  socket: /absolute/path/to/private/api.sock
  interactive: true
  backlog: true
```

Enable `interactive` only for a trusted workspace. It enables task, project and channel creation, channel discussions, status notes, task details, paginated executions (**Запуски**) and reports in agent cards. Task state transitions remain with the external worker. The discussion view shows the latest 100 messages. This option works over either transport. The model still receives only the limited board projection. Private inbox contents, messages, reports and control operations stay outside that projection.

Remove the board section for the basic display, or run with `--no-board` to disable both views.

## Integration tests

Start the Compose service and run the following in a POSIX shell. The database test creates and drops a uniquely named test database on the specified loopback port.

```sh
HOLOSTARK_TEST_RETHINKDB_PORT=28015 uv run --locked --group dev python -m pytest -q tests/test_native_workspace.py tests/test_workspace_activity.py tests/test_workspace_questions.py tests/test_workspace_trace.py
```


Build the image first to enable the optional Docker isolation and cancellation test.

```sh
HOLOSTARK_TEST_PYTHON=1 uv run --group dev python -m pytest -q tests/test_python_canvas.py tests/test_agent_controls.py
```
