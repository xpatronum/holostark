# HoloStark

Talk to J.A.R.V.I.S. or type a question. HoloStark streams the answer in one browser window. You can move a reply to the built-in screen, interrupt playback or continue the conversation by voice.

[Assistant](http://127.0.0.1:8097/) · [Screen](http://127.0.0.1:8097/#board) · [Voice profile](http://127.0.0.1:8097/profile) · [Agent SDK](#build-your-first-agent)

## Quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). Sign in to the Codex CLI or [choose another assistant](#choose-an-assistant). Run commands from the repository root. HoloStark requires Python 3.11 or later. Python 3.12 is the tested choice for the full voice stack.

Choose **one** of the following launch commands. Both serve the same console at [127.0.0.1:8097](http://127.0.0.1:8097/). The assistant and the built-in screen work without Docker, RethinkDB or a workspace service.

### Start with the microphone

Install Git, CMake and a C++ toolchain for the local audio.cpp build. On first launch the console prepares GigaAM, WeSpeaker, Silero VAD and [Jarvis v2](https://huggingface.co/justatom/holostark-jarvis-v2-gguf). It reuses these files on subsequent launches.

Jarvis v2 is for **noncommercial use** under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/). To skip this model, set `microphone: {wake_word: null}` in [`configs/console.local.yaml`](docs/live-voice.md#microphone-settings) before starting.

```sh
uv run --locked holostark run
```

1. Open **[Профиль](http://127.0.0.1:8097/profile)** and [record three phrases](docs/live-voice.md#enroll-your-voice).
2. Return to **Ассистент**, turn on the microphone and say “Джарвис, ты меня слышишь?”
3. Keep talking without repeating the name for [three minutes after each voice turn](docs/live-voice.md#continue-without-repeating-the-name). Say “Подожди” to interrupt and keep listening, or “Стоп” to end the follow-up window. Mute the microphone to stop capture.

Microphone setup enables voice **input**. To hear replies, [enable speech output](#enable-speech-output).

### Start with the keyboard

```sh
uv run --locked holostark run --no-mic
```

Open **[Ассистент](http://127.0.0.1:8097/)** and type a message. This skips microphone setup and model downloads. You can still use speech output.

Choose **EN** or **RU** at the top right of the console. The assistant, screen and voice profile share this preference. During voice enrollment, read the Russian sample phrases as written. [Preview the English interface](docs/images/jarvis-en.png).

To check the environment, run `uv run --locked holostark doctor` and `codex login status`.

## Choose an assistant

The [default configuration](configs/codex.example.yaml) uses your Codex CLI login and keeps six completed exchanges per connection. To switch providers, copy a [provider example](docs/holostark.md#choose-an-assistant) to `configs/console.local.yaml`, edit it and restart the console. Git ignores this local file.

- **Local model** — use [local-llm.example.yaml](configs/local-llm.example.yaml) with the base URL and model ID of a running OpenAI-compatible server.
- **Hermes** — configure a [restricted gateway profile](configs/hermes.example.yaml).
- **Hosted APIs** — see the [OpenAI](configs/openai.example.yaml) and [Anthropic](configs/anthropic.example.yaml) examples.

Use `--config PATH` to select a different file for one launch. It takes precedence over `HOLOSTARK_CONFIG` and `configs/console.local.yaml`.

## Enable speech output

[Drama 3](docs/drama3.md) speaks each sentence through audio.cpp while the assistant writes the rest. Choose one way to provide the speech server.

- **Local** — [prepare a reference recording and transcript](docs/drama3.md#prepare-a-reference-voice). Run `uv run holostark setup lab` to build audio.cpp and download the **22.9 GiB** model. Set `autostart: true` in [`configs/drama3.local.yaml`](docs/drama3.md#start-speech-with-the-console) and restart the console. The separate Voice Lab interface is optional.
- **Existing server** — set `HOLOSTARK_DRAMA3_BASE_URL` to its audio.cpp endpoint including `/v1` before launch. This skips local autostart.

Select **Drama 3** in the speaker menu. For longer answers, Codex can write a short introduction in the same turn. To let a second model write it while the main assistant works, select [parallel voice cues](docs/holostark.md#parallel-voice-cues). Set `speech.cue_provider.mode` to `disabled` to skip introductions.

## Show something on screen

Click **На экран** below a reply or say “Джарвис, выведи на экран план выпуска”. Switch between **Ассистент** and **[Экран](http://127.0.0.1:8097/#board)** without losing the conversation or changing microphones.

The Prism reactor responds to microphone input and speech playback. Click it for a closer look and press Escape to return to your draft. The console respects the reduced motion preference on your device.

The screen is included by default. `--board` opens it first. It does not start a database or enable agents. Use `--no-board` to disable the screen.

![The Prism voice console with an inline GPU utilization chart](docs/images/prism-console.png)

*Example with test providers and synthetic GPU data. Custom charts use the optional Python container.*

### Workspace and agents (optional)

For persistent projects, tasks and agent reports, follow the [workspace setup guide](docs/agents.md#start-a-workspace). On macOS and Linux, the bundled workspace API runs on a private Unix socket and stores its data in RethinkDB. Keep using the same browser tab on port 8097.

Once delegation is configured, open **Экран → Проекты → + Агент** or ask Codex to assign a task. [Manage jobs](docs/agents.md#assign-work) from their cards. The [agent example](configs/agents.example.yaml) enables live web search and Codex workers. Hermes workers are optional.

Follow an agent's [tool calls and child runs](docs/agent-tracing.md) with the [Python client](clients/python/README.md). It works with the interactive workspace above and the [direct RethinkDB adapter](docs/workspace.md#local-rethinkdb). Each adapter keeps its own database.

## Build your first agent

On macOS or Linux, run these commands from the repository root with [uv](https://docs.astral.sh/uv/getting-started/installation/). The Telegram example reads sample posts locally without a bot token, database or model.

```sh
uv run --locked holostark-agent new news --template telegram
uv run --locked holostark-agent run news
```

```text
demo / news · working · Check started
demo / news · working · Reading sample posts
demo / news · done · Telegram mode=sample posts=2 matches=1
```

To manage these agents from the same console, add `--agents` to your launch command.

```sh
uv run --locked holostark run --no-mic --agents --board
```

Open [All agents](http://127.0.0.1:8097/#board?tab=agents) and select **History** on `news`. Each check has one entry. **Run** starts a pass. **Pause** blocks future checks and **Resume** permits them again. To use the microphone, omit `--no-mic` after [voice setup](#start-with-the-microphone).

<details>
<summary>Write a custom check in Python</summary>

To build a worker that counts pending jobs, start with the Python template.

```sh
uv run --locked holostark-agent new queue
```

Replace `agents/queue/agent.py` with this check.

```python
from src.holostark.sdk import LocalAgent


class Agent(LocalAgent):
    def check(self) -> str:
        jobs = self.directory.glob("*.job")
        return f"pending={sum(job.is_file() for job in jobs)}"
```

```sh
touch agents/queue/build.job
uv run --locked holostark-agent run queue
# demo / queue · done · pending=1
```

</details>

[`LocalAgent`](src/holostark/sdk/runtime.py) implements [`IAgent`](src/holostark/agent.py) and handles locking, pause and reporting. `--agents` loads the trusted `./agents` directory. Pass `--agents PATH` to choose another folder. Agents execute with your OS permissions. If you already use a workspace, [add the flag to your existing console command](docs/agents.md#connect-local-agents-to-an-existing-workspace).

[Agent guide](docs/agents.md#your-first-agent) · [Live Telegram setup](docs/agents.md#monitor-telegram-channels) · [Custom API](docs/agents.md#connect-an-api)

## Optional features

| Goal | Setup |
|---|---|
| Look up current information | [Enable Codex web search](docs/holostark.md#web-search-and-board-access). Search is off by default and works independently of the workspace. |
| Plot data from a question | [Enable the Python container](docs/workspace.md#python-charts-on-request) for Codex. Custom charts work without a database. |
| Compare project and agent status | [View workspace charts](docs/workspace.md#voice-and-charts) alongside projects in **Экран → Рядом**. These summaries use the connected workspace and built-in Plotly support. |
| Connect an existing worker | [Publish a status card](docs/agents.md#connect-another-agent) and configure [manual controls](docs/workspace.md#manual-agent-controls) separately. |

## Python environments

The first `uv run` prepares the project environment from [uv.lock](uv.lock). Run `uv run holostark setup voice --dry-run` to preview a full local voice installation. See [microphone setup](docs/live-voice.md#install-the-microphone-dependencies) for offline preparation and Windows capture, and [native build requirements](docs/drama3.md#native-build-requirements) for CPU, CUDA and Metal.

If you prefer pip, activate a Python virtual environment and run `python -m pip install -e .` for the console or `python -m pip install -e ".[lab,evaluation]"` for specific extras. Run `holostark` directly in that environment. The CLI leaves external environments under your control. For microphone support with pip, install matching CPU builds of torch and torchaudio before adding the `mic` extra.

Editable installs keep weights, profiles and generated audio under the checkout. Wheel installs use the user's local data directory. Set `HOLOSTARK_HOME` to select a different workspace.

## Extend the pipeline

| Layer | Interface | Included implementation |
|---|---|---|
| Voice input | [IWakeDetector, IRecognitionProvider, ISpeakerProfile](src/asr/mask.py) | Jarvis v2, GigaAM v4, WeSpeaker |
| Agent harness | [IAgentHarness](src/harness/mask.py) | Direct, Codex CLI, Hermes Agent |
| Model protocol | [ILLMProvider](src/llm/mask.py) | OpenAI-compatible Chat Completions, Anthropic Messages |
| Spoken introductions | [IVoiceCueProvider](src/holostark/cues.py) | Same turn, parallel model or disabled |
| Speech | [ISpeechProvider, IVoiceEngine](src/tts/mask.py) | Drama 3 PCM stream and Voice Lab |
| Python workers | [IAgent](src/holostark/agent.py), [LocalAgent](src/holostark/sdk/runtime.py) | One-pass workers, persistent pause, Telegram channel reader |
| Read-only health | [IMonitor](src/holostark/hub/monitoring.py) | Bounded observations, metrics and findings |
| Agents | [IAgentRuntime, IAgentRegistry](src/holostark/agents.py) | Bounded jobs, local controls, workspace reports |
| Application | [IRegistry, IOutput, IEventSink, IDisplay](src/holostark/mask.py) | Factory registry, WebSocket, optional event export, project screen |

Use `HOLOSTARK_PLUGINS` to register a trusted Python module without editing the console or the dialogue loop. See the [provider example and protocol](docs/holostark.md#add-a-provider). The web client selects registered IDs only.

The [Jarvis v2 detector](docs/live-voice.md#microphone-settings) listens for the name at the start of speech. The console verifies the speaker before transcribing each command. See the [voice activation checklist](TODO.md#voice-activation) for the remaining evaluation work.

## Data flow

The default microphone path runs locally. The selected assistant receives verified voice requests, including follow-ups while the conversation window is open, or explicitly typed messages together with the recent conversation. The Codex adapter disables shell commands. Web search and workspace reads are opt-in. When configured, search queries and requested board details can be sent to Codex. Hermes can run tools and retain data according to its gateway profile. Use a restricted profile for voice. In parallel mode the secondary model also receives the current request when a style is selected. Speech providers receive spoken introductions and answer phrases. Speaker verification is a convenience filter and can make mistakes.

The console binds to loopback. Keep the ports private. Voice Lab stores synthesis jobs locally. Weights, references, profiles, credentials and generated audio are excluded from Git. Bring your own reference audio with permission to use it.

## Tests

```bash
uv run --locked --group dev python -m pytest -q
```

Run the browser logic tests with `node --test tests/*.mjs` on Node.js 22 or later. The Python tests use mock providers. Optional local integration checks run when their CPU models and fixtures are available.

## License

HoloStark uses the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE). Section 2 excludes Anthropic and related parties defined there.

Third-party dependencies and downloaded models retain their own licenses. The [Jarvis v2 weights](docs/live-voice.md) are licensed under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/).
