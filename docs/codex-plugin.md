# HoloStark Live Status for Codex

Ask Codex who is working, which questions need a reply, or how many tokens a project has used. The optional [plugin](../plugins/holostark/plugin.json) reads one snapshot per tool call. Use the returned link to follow the [live panel](live-status.md) in HoloStark.

## Install

Start the [direct RethinkDB workspace](workspace.md#local-rethinkdb) with this version of HoloStark. Check that the project board opens in the environment where Codex runs. The plugin needs Python 3 and a Codex client with local plugin support. Its stdio server uses only the Python standard library.

From the repository root, use the [repository marketplace](../.agents/plugins/marketplace.json) when the console listens on port 8097 and `python3` is on PATH.

```sh
codex plugin marketplace add .
codex plugin add holostark@holostark-local
```

For a different port or a Windows Python launcher, use a personal copy instead. Replace `1122` with the console HTTP port. The RethinkDB driver port belongs to the console only.

**Linux, macOS or WSL**

```sh
market=$(python3 plugins/prepare.py --port 1122)
codex plugin marketplace add "$market"
codex plugin add holostark@holostark-local
```

**Windows PowerShell**

```powershell
$market = py -3 plugins/prepare.py --port 1122
codex plugin marketplace add $market
codex plugin add holostark@holostark-local
```

The [preparation script](../plugins/prepare.py) writes to `~/.local/share/holostark/codex-marketplace`. It selects the Windows launcher when present. The script does not edit Codex configuration. Run the install commands in each Codex environment where you want the tool. A Windows client can reach a WSL console when the same loopback URL works from Windows.

## Use

Run `codex plugin list --marketplace holostark-local --json` to check the installation. Start a fresh conversation or restart the desktop client to pick up the installed copy. Select **HoloStark Live Status** or invoke the skill by name.

- `$holostark:live-status Кто сейчас работает и где ждут моего ответа?`
- `$holostark:live-status What is Codex working on in the Docs project?`
- `$holostark:live-status Сколько токенов потратил агент Search за всё время?`

The server exposes a single read-only tool, `live_status`.

| Optional argument | Meaning |
| --- | --- |
| `project` | Exact project ID or case-insensitive project name. If names collide, use a channel or project ID. |
| `run` | Exact channel ID from the board. |
| `agent` | Case-insensitive agent name. |
| `titles` | Include public execution titles. Off by default. |

Counts cover all matching records. The response includes up to 12 runs, active first, and up to 12 service cards. Service availability is separate from ongoing work. The snapshot includes current runs and each agent’s latest run per channel. All-time token totals count measured input and output once. Missing measurements stay unknown. Account limits can be stale or absent and do not belong to an individual agent.

Each question group shows the project (via the channel ID), channel name, agent, counts waiting for you and counts awaiting agent confirmation. Its link opens that channel’s inbox. The tool lists up to 12 groups, prioritizing those waiting for you. Totals include omitted groups. If pending replies span several channels, the main questions link opens the full inbox.

## Data flow

The [stdio process](../plugins/holostark/server.py) makes two GET requests to `127.0.0.1` when called. It reads the local page token into memory and requests `/api/workspace/live-status/summary` with that token. Redirects and HTTP proxy settings are ignored. The [summary](../src/holostark/live_summary.py) contains project names, channel names and IDs, agent IDs, states, timings, counts, progress and optional titles. These fields enter the Codex conversation when the tool runs. Keep names and titles suitable for sharing with the configured model.

The tool omits task and question bodies, user answers, instructions, command arguments, trace contents, raw session logs and the page token. It cannot post an answer, start an agent, enable a microphone, or change a schedule. It does not publish new Codex conversations on the board. See [selected-turn observation](../clients/python/README.md#observe-a-selected-codex-turn) to connect an existing agent.

## Update or remove

Codex installs a cached copy. After updating the repository, refresh the personal copy with the same preparation command if you used one. Repeat `codex plugin add holostark@holostark-local` and start a fresh conversation. To switch between marketplace sources or uninstall, run the following commands.

```sh
codex plugin remove holostark@holostark-local
codex plugin marketplace remove holostark-local
```

The [OpenAI packaging guide](https://developers.openai.com/plugins/build/plugins) describes local marketplaces and the portable plugin format.
