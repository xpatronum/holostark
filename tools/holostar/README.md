# HoloStar

[Open in HoloStark](http://127.0.0.1:8097/#board) · [Open standalone](http://127.0.0.1:8094) · [Local API](http://127.0.0.1:8094/api/board)

HoloStar tracks Codex agents and voice responses on a local dashboard. The embedded
and standalone views share one HoloStar service and one RethinkDB database. Each
view stores its own role aliases in your browser.

The dashboard currently uses Russian labels. This guide gives their English
equivalents. Select J.A.R.V.I.S., the coordinator in the center, or any agent to
see details. Use the pencil icon to rename a role in this browser. Search for
tasks under **Runs**. **Events** shows the selected project's 40 most recent
events and their sources. **Pause** stops updates in the current tab.

## Install HoloStar

Start with the [HoloStark setup](../../README.md#start-with-the-keyboard). You also need a running Docker engine and Docker Compose. From the repository root, run

```bash
uv run holostark setup board
uv run holostark run board
```

The setup script creates a database password on first use and starts RethinkDB.
It installs the board extra, the event handler and the
`~/.local/bin/holostar` command (`holostar.cmd` on Windows). Run it again to update them from your checkout.
It leaves your Codex settings unchanged. The dashboard can receive voice events
even before your first Codex session.

### systemd user service

On Linux or WSL with systemd, stop the foreground server before starting the service. The installer detects
the repository root and writes it into the local unit file. Save any manual
edits to that file before replacing it.

```bash
uv run holostark service board
systemctl --user daemon-reload
systemctl --user start holostar
systemctl --user status holostar
```

Use `systemctl --user edit holostar` for local overrides so they survive a
reinstall. If you move the checkout, rerun the installer and `daemon-reload`,
then run `systemctl --user restart holostar`. To keep the project linked to
its history, create a symlink at the old path pointing to the new checkout.
Set the service's `HOLOSTAR_PROJECT_ALIAS` environment variable to the absolute
path of that symlink.

To stop both the dashboard and the database, run

```bash
systemctl --user stop holostar
docker compose -f tools/holostar/compose.yaml stop
```

## Data and API

The voice server hosts the embedded dashboard and forwards `/board/api/board`
requests to `127.0.0.1:8094/api/board`. This route returns HTTP 503 when HoloStar
is unavailable. The browser polls the API every two seconds. The API reads from
RethinkDB.

RethinkDB listens on `127.0.0.1:28015` with its web admin interface disabled.
Keep both the HTTP and database driver ports private. Do not expose them through
tunnels.

The database password lives outside the repository in `~/.config/holostar/db.conf`
with permissions `0600`. The file contains `initial-password=<secret>`. RethinkDB
uses that setting when it creates the database. Back up the file together with
the `holostar_holostar_data` volume.

### Codex metadata

Every 1.5 seconds, the collector opens the local Codex files `state_5.sqlite`
and `thread_history_1.sqlite` in read-only mode. The schema was tested with
Codex CLI 0.177.3. The collector reads metadata without needing conversation
files, command text or command output.

HoloStar stores project names, short task names, session IDs, models, timestamps,
action types and states. **Idle** means a turn is still open and has gone five
minutes without an event.

The `holostar.boards` table holds the current snapshot. The `holostar.events`
table holds the event log. Importing the same state transition twice produces
one entry. The `source` field distinguishes events imported from Codex history
from those sent by hooks, agents or the voice server.

### Agent status

Run `~/.local/bin/holostar` in an agent's terminal to see the current team and
recent events. The command uses the process's `CODEX_THREAD_ID` to identify the
session. Pass one stage to publish a milestone as well. The supported stages
are `inspect`, `design`, `implement`, `verify`, `review`, `evaluate`, `done` and
`blocked`.

The installer places copies of `agent.py`, `collector.py`, `store.py` and `hook.py`
in `~/.local/share/holostar/holostar/`.

### Voice events

HoloStark sends an event when a response starts, finishes, fails or gets
interrupted. Agent harnesses can also report `tool_started`, `tool_completed`,
`subagent_started` and `approval_required`. The dashboard displays these events
without granting approvals or recording tool names, arguments or results.

Start HoloStar and make sure both services share the local inbox
at `~/.local/state/holostar/inbox`. The collector writes these events to
`holostar.events` with `source` set to `voice`. Each voice connection gets a
random ID. Events contain no text or audio.

## Codex hooks

Windows and WSL use separate Codex profiles. Each profile needs its own
[hook approvals](https://learn.chatgpt.com/docs/hooks).

### WSL

1. Add the rules from [hooks.example.json](hooks.example.json) to
   `~/.codex/hooks.json`. If you already use hooks, merge the lists for each
   event to keep your existing handlers.
2. Open `/hooks` in Codex. Review the commands that run
   `$HOME/.local/share/holostar/hook.py` and approve them.
3. Start a new session to use the rules.

### Windows

Configure the Windows Codex profile to run `hook.py` with Python. Review the
handlers under **Settings → Hooks**. To collect Windows events in WSL, set
`HOLOSTAR_WINDOWS_INBOX` for the HoloStar service to the WSL path for
`%USERPROFILE%\.local\state\holostar\inbox`. Restart the service. **Windows**
will appear in the project menu.

### Event delivery

The handler keeps only allowlisted fields, writes each JSON file atomically to
`~/.local/state/holostar/inbox` and exits. The collector removes the file once
RethinkDB confirms the write. Events stay queued while the database is
unavailable.

You can disable hooks in the same menu where you approved them. **Codex history**
and **Agent** events work independently of hook approvals.

## Tests

```sh
uv run --locked --group dev python -m pytest -q tools/holostar
```
