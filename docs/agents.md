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
