# HoloStar workspace

HoloStar runs inside HoloStark's FastAPI process. **Ассистент** (`/#voice`), **Экран** (`/#board`) and **Доска** (`/#workspace`) share one browser tab and dialogue connection. Open the board manually or say “Джарвис, открой доску”. A running microphone stays active when you change views. Use its stop button on the board to turn it off.

## Local RethinkDB

From a source checkout with Docker Compose and uv, run

```sh
docker compose -f docker-compose.rethinkdb.yaml up -d --wait
uv run --extra board holostark run --board --no-mic --config configs/rethinkdb.example.yaml
```

Open [the workspace](http://127.0.0.1:8097/#workspace). This command starts in keyboard mode. Remove `--no-mic` for microphone setup. To keep your harness and voice configuration, put the following section in your existing `configs/console.local.yaml` and run `uv run --extra board holostark run --board`.

```yaml
board:
  type: rethinkdb
  port: 28015
  database: holostark
  backlog: true
```

The Compose file runs only RethinkDB. It binds the unauthenticated driver port to IPv4 loopback and disables the web admin UI. Use a trusted single-user machine. Local processes can access this database directly. To use a different port, set `HOLOSTARK_RETHINKDB_PORT` for Compose and change `board.port` to match. Use a new database for this schema. HoloStark creates the tables and message index on first connection. It does not migrate another board.

The named volume `board_data` survives `docker compose -f docker-compose.rethinkdb.yaml down`. Use `up -d --wait` to start it again. While the database is unavailable the voice console stays usable and the board shows its connection status. A shared changefeed invalidates cached snapshots. The browser waits for changes only while the board is visible.

## Using the board

Create a project with **+ Проект**. Every project starts with **Общий**. Select a channel in the sidebar, then use **+ Канал** to add one or the star to favorite the project in your browser. Search with **⌘ K** or **Ctrl K**. A channel link includes its stable `run` identifier.

Use **+ Задача** to add a task and click a card under **Задачи** to change its state. Stale edits are rejected when another writer has modified that task. Use **Обсуждение** to post a message to the channel or address an agent. This stores a message without invoking a model. The discussion shows the latest 100 messages. The event view shows up to 150 recent changes across the workspace, with up to 24 entries per task or agent.

The map shows status reports from connected agents. A launch reported by a harness during a conversation is shown separately under **Экран → Запуски**. A launch alone gives no channel ID or durable agent state.

## Agent access

Use **Скопировать RUN** in a channel. A trusted local integration can publish a status and read messages using the same loopback API. Run this example from the project environment after setting `RUN` to the copied value.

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

To view an existing workspace, keep `board: {type: holostar, port: 8787}`. This uses the existing API and requires no local database driver. The full board shows projected projects, agents and tasks. Its timeline uses their latest updates. Editing, channel discussions and service-specific controls remain in the original service. Set `backlog: true` for reviewed task submission from the assistant.

Remove the board section for the basic display, or run with `--no-board` to disable both views.

## Integration tests

Start the Compose service and run the following in a POSIX shell. The database test creates and drops a uniquely named test database on the specified loopback port.

```sh
HOLOSTARK_TEST_RETHINKDB_PORT=28015 uv run --locked --extra board --group dev python -m pytest -q tests/test_native_workspace.py
```
