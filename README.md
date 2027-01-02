# HoloStark

Run a Python function, listen for messages and assignments, or give a model a task and a Markdown instruction file. HoloStark handles discovery, locking, pause and history. The local board and the voice assistant are optional.

[Python agent](#build-your-first-agent) · [Messages and tasks](docs/agents.md#messages-and-assignments) · [Custom instructions](#run-an-agent-with-custom-instructions) · [Build a wheel](#build-and-install-a-wheel) · [Project board](docs/workspace.md) · [Agent traces](docs/agent-tracing.md) · [Voice input](docs/live-voice.md) · [Speech](docs/speech.md)

## Quick start

Use [uv](https://docs.astral.sh/uv/getting-started/installation/) on Linux, WSL or macOS with Python 3.11 or later. This example counts files locally. It needs no model login, database, Docker or microphone.

```sh
git clone https://github.com/xpatronum/holostark.git
cd holostark
uv sync --locked --python 3.12
source .venv/bin/activate
holostark agent new queue --template yaml
touch agents/orders.csv
holostark agent inspect queue
holostark agent run queue
```

The last line should read `demo / queue · done · pending=1`. Run `new` only once. Edit `agents/queue.yaml` or `agents/queue.py` and run the same command again. The repository ignores `agents/`. Treat it as trusted code with your OS permissions.

To see the result in a browser, start `holostark agent board` and open [All agents](http://127.0.0.1:8097/#board?tab=agents). **Run** starts one pass, **Pause** blocks future passes and **Resume** permits them again. [Preview the board](docs/images/local-agent-board.png).

## Listen for events

With the [workspace running](docs/agents.md#start-a-workspace), create the example once and leave the listener in the foreground.

```sh
holostark agent new analyst --template events --run research
holostark serve-agent analyst
```

The second command finds `agents/analyst.yaml` and loads the [Python class](src/holostark/agents/templates/events.py.in) from `agents/analyst.py`. From another terminal in the same environment, try a direct message and a task.

```sh
holostark agent say "Count these words" --by editor --to analyst --run research
holostark agent task "Review the draft" --by editor --agent analyst --run research
```

Expect `Received 3 words` and `Counted 3 words`. The sample uses no model. Pause and resume with `holostark agent pause analyst` and `holostark agent resume analyst`. Use Ctrl+C to exit. See [event handlers](docs/agents.md#listen-for-events) for custom callbacks, delivery guarantees and a schedule that works offline.

## Build your first agent

The generated [Python template](src/holostark/agents/templates/queue.py.in) receives a typed [`AgentContext`](src/holostark/agents/context.py). You can also write the following two files yourself.

`agents/queue.yaml`

```yaml
entrypoint: ./queue.py:check
paths:
  inbox: .
settings:
  pattern: '*.csv'
```

`agents/queue.py`

```python
from holostark.agents import AgentContext, AgentError


def check(ctx: AgentContext) -> str:
    pattern = ctx.settings["pattern"]
    if not isinstance(pattern, str):
        raise AgentError("Set settings.pattern to a filename pattern.")
    ctx.progress("Counting CSV files")
    files = ctx.paths["inbox"].glob(pattern)
    return f"pending={sum(file.is_file() for file in files)}"
```

**Where does `ctx` come from?** The [CLI](src/holostark/agents/cli.py) selects `queue.yaml`. The [runtime](src/holostark/agents/runtime.py) checks the pause flag and takes the agent lock before loading `queue.py`. It creates a fresh `AgentContext` and calls `check(context)` once. Here `ctx.paths["inbox"]` is the directory containing the YAML and `ctx.settings["pattern"]` is `"*.csv"`. You choose the keys. `ctx.progress()` and the returned string become public history entries.

`holostark agent inspect queue` shows the function, context keys and types without importing the worker. Use [the field reference](docs/agents.md#what-is-in-ctx) for details. To run by path or from your own Python program, use either entry point below.

```sh
python -m holostark.agents run --config agents/queue.yaml
```

```python
from holostark.agents import load_agent

agent = load_agent("agents/queue.yaml", publish=lambda event: print(event["note"]))
result = agent.run()
```

### Give another agent a task

The CSV pattern above is an ordinary file filter. Two agents communicate through the [workspace](docs/agents.md#messages-and-assignments). Run both with `--publish` and the same `run` in YAML. This is the sender's handler.

```python
from holostark.agents import AgentContext


async def check(ctx: AgentContext) -> str:
    await ctx.send("counter", "New draft for word count")
    receipt = await ctx.delegate(agent="counter", task="New release available today")
    return f"Queued {receipt.id}"
```

The [two-agent walkthrough](docs/agents.md#messages-and-assignments) uses `await ctx.messages()` and `await ctx.tasks.pending()` in a single pass. For automatic delivery, run a [listener](#listen-for-events) in the same channel. Delegation queues work without starting a process or calling a model.

## Run an agent with custom instructions

```sh
holostark agent new reviewer --template assistant
holostark agent inspect reviewer
```

Edit `agents/reviewer.md` to define the role and rules. Set `task` in `agents/reviewer.yaml` to the input for one run. A minimal model agent needs only these three fields.

```yaml
harness: {type: codex}
instructions_file: ./reviewer.md
task: "Review this release note: The import job now retries failed downloads."
```

The next command uses the selected model. The template uses your local Codex CLI login. [Choose Hermes or an API endpoint](docs/agents.md#model-agents) to use another provider.

```sh
holostark agent run reviewer && cat agents/.reviewer.result.txt
```

HoloStark sends the instructions and task to that provider. It saves the last successful reply beside the YAML. The board receives a completion notice. To keep everything in one YAML file, replace `instructions_file` with `instructions: "Explain the change in one sentence."`. Python agents can use the same fields through `ctx.instructions`. Their function decides how to use the text.

[More examples](docs/agents.md#your-first-agent) · [Offline Telegram sample](docs/agents.md#monitor-telegram-channels) · [Connect an API](docs/agents.md#connect-an-api) · [Pause and repeat](docs/agents.md#files-and-lifecycle)

## Build and install a wheel

From a clean checkout, build the source archive and wheel, then install into a fresh environment. The check runs with Python isolated from the checkout.

```sh
uv build
uv venv --python 3.12 .venv-wheel
uv pip install --python .venv-wheel/bin/python dist/holostark-*.whl
.venv-wheel/bin/python -I tests/smoke_distribution.py
```

Application code and packaged resources live in [`src/holostark`](src/holostark). Import `holostark.agents` from the installed package. The [templates](src/holostark/agents/templates) ship in the wheel. The [tracing client](clients/python/README.md) has its own distribution. Keep private agent folders, model weights and local settings outside `src`.

## Choose an installation

Install one row in your active environment. Use the checkout commands until a release is available on your package index.

| Features | From this checkout | From a package index |
|---|---|---|
| Agent SDK, CLI, project board, RethinkDB client, text assistant and speech clients | `uv pip install .` | `uv pip install holostark` |
| Base plus WAV transcription and microphone input | `uv pip install '.[stt]'` | `uv pip install 'holostark[stt]'` |

The extra adds audio processing for browser input and WAV files. Windows loopback capture has a separate `capture` extra. All voice services are optional. HoloStark leaves model installation and service startup to you.

### Start with the keyboard

Stop the local board first if it uses port 8097. Sign in to the Codex CLI or [choose another assistant](#choose-an-assistant).

```sh
holostark run
```

Open the [assistant](http://127.0.0.1:8097/) and type a message. Use `holostark run --no-mic` to disable configured microphone input for this session. Speech output works independently.

Choose **EN** or **RU** at the top right of the console. The assistant, screen and voice profile share this preference. [Preview the English interface](docs/images/jarvis-en.png).

### Start with the microphone

1. Install `.[stt]` and start an OpenAI-compatible transcription service.
2. Copy `voice.stt` from [voice.example.yaml](configs/voice.example.yaml) into `configs/console.local.yaml`. Set your service URL and model ID.
3. Run `holostark run`. In [Assistant](http://127.0.0.1:8097/#voice), click the microphone and say one phrase. Capture ends automatically.

Add [a wake detector or a spoken name](docs/live-voice.md#microphone-settings) for hands-free listening. [Speaker verification](docs/live-voice.md#enroll-your-voice) requires an explicitly selected plugin. To [transcribe a WAV file](docs/live-voice.md#transcribe-a-wav-file) without starting the console, run `holostark transcribe recording.wav`.

Upgrading from automatic setup? Follow the [migration guide](docs/live-voice.md#migrating-an-existing-install) before enabling the microphone.

## Choose an assistant

The [default configuration](configs/codex.example.yaml) uses your Codex CLI login and keeps six completed exchanges per connection. To switch providers, copy a [provider example](docs/holostark.md#choose-an-assistant) to `configs/console.local.yaml`, edit it and restart the console. Git ignores this local file.

- **Local model** — use [local-llm.example.yaml](configs/local-llm.example.yaml) with the base URL and model ID of a running OpenAI-compatible server.
- **Hermes** — configure a [restricted gateway profile](configs/hermes.example.yaml).
- **Hosted APIs** — see the [OpenAI](configs/openai.example.yaml) and [Anthropic](configs/anthropic.example.yaml) examples.

Use `--config PATH` to select a different file for one launch. It takes precedence over `HOLOSTARK_CONFIG` and `configs/console.local.yaml`.

## Enable speech output

Speech output works independently of the microphone. Add [`voice.tts`](configs/speech.example.yaml) to your local console YAML, set your service URL, model, voice ID and PCM sample rate, then run `holostark run --no-mic`. Choose **Off** in the speaker menu for text only. Without configured speech providers the console hides this menu.

The base install can stream [OpenAI-compatible speech or ElevenLabs](docs/speech.md). The service manages its own models. Existing users can [migrate from Voice Lab](docs/speech.md#moving-from-the-bundled-runtime). To use a custom protocol, register an [`ISpeechProvider`](docs/holostark.md#add-a-provider) plugin.

## Project screen and assistant reports

Open [Screen](http://127.0.0.1:8097/#board) for a full-window project board. The assistant stays at [Assistant](http://127.0.0.1:8097/#voice). Select **Expand** (**Развернуть**) under a reply to view its text or chart in the assistant.

The direct RethinkDB board includes [Live Status](docs/live-status.md) beside the project overview and agent list. See current runs, questions, measured tokens and account limits in the [panel preview](docs/live-status/board.png). The panel makes no model calls. The optional [Codex plugin](docs/codex-plugin.md) reads a compact snapshot on request.

The Prism reactor responds to microphone input and speech playback. Click it for a closer look and press Escape to return to your draft. The console respects the reduced motion preference on your device.

The screen is included by default. `--board` opens it first. It does not start a database or enable agents. Use `--no-board` to disable the screen.

![The Prism voice console with an inline GPU utilization chart](docs/images/prism-console.png)

*Example with test providers and synthetic GPU data. Custom charts use the optional Python container.*

### Workspace and agents (optional)

For persistent projects, tasks and agent reports, follow the [workspace setup guide](docs/agents.md#start-a-workspace). On macOS and Linux, the bundled workspace API runs on a private Unix socket and stores its data in RethinkDB. Keep using the same browser tab on port 8097.

Once delegation is configured, open **Экран → Проекты → + Агент** or ask Codex to assign a task. [Manage jobs](docs/agents.md#assign-work) from their cards. The [agent example](configs/agents.example.yaml) enables live web search and Codex workers. Hermes workers are optional.

Follow an agent's [tool calls and child runs](docs/agent-tracing.md) with the [Python client](clients/python/README.md). It works with the interactive workspace above and the [direct RethinkDB adapter](docs/workspace.md#local-rethinkdb). Each adapter keeps its own database.

## Optional features

| Goal | Setup |
|---|---|
| Look up current information | [Enable Codex web search](docs/holostark.md#web-search-and-board-access). Search is off by default and works independently of the workspace. |
| Plot data from a question | [Enable the Python container](docs/workspace.md#python-charts-on-request) for Codex. Custom charts work without a database. |
| Compare project and agent status | Open the [interactive summary](docs/workspace.md#voice-and-charts) from the assistant and filter by project. |
| Connect an existing worker | [Publish a status card](docs/agents.md#connect-another-agent) and configure [manual controls](docs/workspace.md#manual-agent-controls) separately. |

## Python environments

The longer guides use `uv run --locked` to prepare an environment from [uv.lock](uv.lock). Include the desired extra when launching from source, for example `uv run --locked --extra stt holostark run`. With an activated environment, use `holostark` directly. Existing `holostark-agent` and `holostark-workspace` commands remain available as aliases for `holostark agent` and `holostark workspace`.

`holostark doctor` lists missing audio dependencies. See [microphone setup](docs/live-voice.md#install-the-microphone-dependencies) and [Windows capture](docs/live-voice.md#optional-windows-capture). The `board` and `tts` extras remain compatibility aliases. Upgrading keeps previously installed packages in your environment. Use a fresh virtual environment for a clean install.

Editable installs use the checkout for configuration and profile data. Wheel installs use the user's local data directory. Set `HOLOSTARK_HOME` to select a different workspace.

## Extend the pipeline

| Layer | Interface | Included implementation |
|---|---|---|
| Voice input | [IWakeDetector, IRecognitionProvider, ISpeakerEncoder, ISpeakerProfile](src/holostark/stt.py) | HTTP clients for transcription and wake detection, optional speaker profile |
| Agent harness | [IAgentHarness](src/holostark/harness/mask.py) | Direct, Codex CLI, Hermes Agent |
| Model protocol | [ILLMProvider](src/holostark/llm/mask.py) | OpenAI-compatible Chat Completions, Anthropic Messages |
| Spoken introductions | [IVoiceCueProvider](src/holostark/cues.py) | Same turn, parallel model or disabled |
| Speech | [ISpeechProvider, IVoiceEngine](src/holostark/tts/__init__.py) | Streaming PCM clients and custom speech plugins |
| Python workers | [IAgent](src/holostark/agent.py), [LocalAgent](src/holostark/agents/runtime.py) | One-pass workers, persistent pause, Telegram channel reader |
| Read-only health | [IMonitor](src/holostark/hub/monitoring.py) | Bounded observations, metrics and findings |
| Agents | [IAgentRuntime, IAgentRegistry](src/holostark/jobs.py) | Bounded jobs, local controls, workspace reports |
| Application | [IRegistry, IOutput, IEventSink, IDisplay](src/holostark/mask.py) | Factory registry, WebSocket, optional event export, project screen |

Use `HOLOSTARK_PLUGINS` to register a trusted Python module without editing the console or the dialogue loop. See the [provider example and protocol](docs/holostark.md#add-a-provider). The web client selects registered IDs only.

## Data flow

The microphone starts only on request. The [input mode](docs/live-voice.md#microphone-settings) determines which services receive your audio. Without a speaker profile, any nearby speaker can issue commands while the microphone is active. The selected assistant receives typed messages or accepted transcripts and recent conversation history.

The Codex adapter disables shell commands. Web search and workspace reads are opt-in. When configured, search queries and requested board details can be sent to Codex. Hermes can run tools and retain data according to its gateway profile. Use a restricted profile for voice. In parallel mode the secondary model also receives the current request when a style is selected. Speech providers receive spoken introductions and answer phrases. Speaker verification is a convenience filter and can make mistakes.

The console binds to loopback. Keep the ports private. Keep credentials in environment variables and local settings in the Git-ignored console YAML.

## Tests

```bash
uv run --locked --group dev python -m pytest -q
```

Run the browser logic tests with `node --test tests/*.mjs` on Node.js 22 or later. The Python tests use mock providers. Additional integration checks use optional services or system libraries.

## License

HoloStark uses the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE). Section 2 excludes Anthropic and related parties defined there.

Third-party dependencies and external models retain their own licenses.
