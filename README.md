# HoloStark · AI Voice

HoloStark is a voice assistant with streaming text and speech. Type a message or speak into a microphone. The console displays the reply as it arrives, and [Drama 3](docs/drama3.md) starts speaking the first sentence through audio.cpp while the assistant writes the rest.

[Voice console](http://127.0.0.1:8097/) · [Voice Lab](http://127.0.0.1:8095/) · [Voice profile](http://127.0.0.1:8097/profile) · [Workspace](http://127.0.0.1:8097/#board) · [Agent SDK](#build-your-first-agent)

## Start with the microphone

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), Git, CMake and a C++ toolchain. With a signed-in Codex CLI, run this from the checkout.

```sh
uv run holostark run
```

The first launch prepares the microphone, builds audio.cpp on CPU and downloads GigaAM, WeSpeaker, Silero VAD and [Jarvis v2](https://huggingface.co/justatom/holostark-jarvis-v2-gguf). Subsequent launches reuse the local files. Open the [voice profile](http://127.0.0.1:8097/profile) and enroll your voice. Microphone capture starts only when you turn it on.

Jarvis v2 is for **noncommercial use** under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/). To skip it, set `microphone: {wake_word: null}` in [`configs/console.local.yaml`](docs/live-voice.md#microphone-settings) before launch. Use `--no-mic` for a keyboard-only start. Voice Lab for speech output is a separate [optional feature](#choose-features).

## Start with the keyboard

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). HoloStark requires Python 3.11 or later. Python 3.12 is the tested choice for the full voice stack. Run commands from the repository root in a terminal or PowerShell.

The default assistant uses a signed-in Codex CLI.

```sh
uv run --locked holostark doctor
codex login status
uv run --locked holostark run --no-mic
```

To use a running **local model** without Codex, copy [local-llm.example.yaml](configs/local-llm.example.yaml) to `configs/local.yaml` and set `base_url` and `model` to match your server. vLLM and other OpenAI-compatible servers share the same streaming adapter.

```sh
uv run --locked holostark run --no-mic --config configs/local.yaml
```

Open [the console](http://127.0.0.1:8097/) and type a message. The first `uv run` prepares a project environment from [uv.lock](uv.lock). The keyboard console needs no model downloads, GPU, Docker, PyTorch or Whisper. Your chosen model server has its own requirements.

See [assistant configuration](docs/holostark.md#choose-an-assistant) for Codex, Hermes, OpenAI and Anthropic examples. By default the console keeps six completed exchanges per connection. Set `history_turns: 0` to disable local conversation history.

The web interface and voice enrollment prompts are currently in Russian. The Prism reactor responds to microphone input and speech playback. Click it for a closer look and press Escape to return to your draft. The console respects the reduced motion preference on your device.

## Show something on screen

[Workspace](http://127.0.0.1:8097/#board) shares the console, conversation and audio controls. Open the workspace directly or use the display action below a reply. The answer appears as it streams. When the assistant delegates work, the screen opens the corresponding project channel.

`uv run holostark run` includes the [screen](docs/holostark.md#native-screen). Use `--no-board` to disable it. The assistant and its display work without a database.

To plot a series from a spoken or typed request, enable the optional [Python container](docs/workspace.md#python-charts-on-request). Try a chart from the **+** menu. Switch between the chart and its summary below the reply, or open the result in the workspace. Each reply keeps its own last report, so you can revisit an earlier chart after asking for changes.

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

[`LocalAgent`](src/holostark/sdk/runtime.py) implements [`IAgent`](src/holostark/agent.py) and handles locking, pause and reporting. Run `uv run --locked holostark-agent board` to inspect both agents in a browser.

[Agent guide](docs/agents.md#your-first-agent) · [Live Telegram setup](docs/agents.md#monitor-telegram-channels) · [Custom API](docs/agents.md#connect-an-api) · [RU](docs/agents.ru.md)

### Workspace and agents

With a board configured, ask the assistant for a status summary. Open the report in the workspace to see Plotly charts alongside live projects. Both analytics and projects have a full-width view. Use [manual agent controls](docs/workspace.md#manual-agent-controls) to start, stop or pause configured workers from the project screen.

HoloStark includes the workspace API and agent CLI. To delegate research to Codex or Hermes from the same screen, follow the [agent guide](docs/agents.md). On macOS or Linux, start the database and workspace in one terminal.

```sh
docker compose -f docker-compose.rethinkdb.yaml up -d --wait
uv run --extra board holostark-workspace
```

In another terminal, launch the console and create an agent from the projects view.

```sh
uv run --extra board holostark run --no-mic --config configs/agents.example.yaml
```

Remove `--no-mic` for voice input. Try typing “Use two agents to compare SQLite and DuckDB for analytics.” Existing users can copy the `board` and `delegation` sections into `configs/console.local.yaml`. See [paged discovery and review queues](docs/agents.md#paged-discovery-and-review-queues), [external Codex hooks](docs/agents.md#observe-external-codex-subagents), [private monitors](docs/workspace.md#monitor-settings-and-private-replies), [web search](docs/holostark.md#web-search-and-board-access) and [the direct RethinkDB adapter](docs/workspace.md#local-rethinkdb).

## Choose features

For local speech input and output, use the same command on every platform. The `voice` preset selects Voice Lab and the microphone. It also sets up WASAPI on Windows or when Windows Python is reachable from WSL. The full setup includes a **22.9 GiB** model download.

```sh
uv run holostark setup voice --dry-run
uv run holostark setup voice
```

For a smaller install, choose individual features below. `doctor --json` reports the OS, CPU architecture, selected backend, tool paths, installed models and missing Python modules. Add `--no-download` to skip model weights. A native build may still fetch source code.

| Feature | Setup command | What it adds |
|---|---|---|
| [Voice Lab](docs/drama3.md) | `uv run holostark setup lab` | Builds the audio.cpp server and downloads 22.9 GiB of Drama 3 weights. Supply a reference WAV and transcript before starting. |
| [Microphone](docs/live-voice.md) | `uv run holostark setup mic` | Optional preinstallation of the dependencies and weights that `run` prepares automatically. |
| [Windows playback capture](docs/live-voice.md#choose-a-capture-mode) | `uv run holostark setup capture` | Adds WASAPI capture on Windows or WSL. Echo cancellation also needs SpeexDSP. |
| [Pronunciation checks](docs/drama3.md#optional-pronunciation-checks) | `uv run holostark setup evaluation` | Adds CPU Whisper for Voice Lab. |
Combine features in one command, for example `uv run holostark setup lab mic`. Each setup keeps previously installed extras. Start the console and, if needed, the local speech server in their own terminals.

```sh
uv run holostark run
uv run holostark run lab
```

The default command `uv run holostark` starts the console. For remote speech, set `HOLOSTARK_DRAMA3_BASE_URL` to an audio.cpp endpoint including `/v1`. You can skip the local Voice Lab setup in this case.

### Platform selection

The launcher detects Linux, WSL, Windows and macOS. Voice Lab selects CUDA when the NVIDIA driver reports a GPU, Metal on Apple Silicon and CPU otherwise. A CUDA build requires the CUDA Toolkit. Override the build with `uv run holostark setup lab --backend cpu`. The launcher remembers the backend from the local CMake build. Native builds require Git, CMake and a C++ toolchain. See [platform notes](docs/drama3.md#native-build-requirements).

Browser input is the portable microphone option. Windows and WSL can also use WASAPI. On Apple Silicon the locked ONNX Runtime package for microphone input and evaluation requires macOS 14 or newer. Only Linux and WSL with systemd support the user service installer.

### Python environments

[pyproject.toml](pyproject.toml) defines the base dependencies and optional extras. [uv](https://docs.astral.sh/uv/concepts/projects/sync/) installs the selected extras into the project environment. The lockfile uses CPU builds of PyTorch on Linux and Windows for speaker verification. WSL installs the Windows helper dependencies into an isolated Windows directory.

If you prefer pip, activate a Python virtual environment and run `python -m pip install -e .` for the console or `python -m pip install -e ".[lab,evaluation]"` for specific extras. Run `holostark` directly in that environment. The CLI leaves external environments under your control. For microphone support with pip, install matching CPU builds of torch and torchaudio before adding the `mic` extra.

Editable installs keep weights, profiles and generated audio under the checkout. Wheel installs use the user's local data directory. Set `HOLOSTARK_HOME` to select a different workspace.

## Enable voice

1. [Start Drama 3 with the console](docs/drama3.md#start-speech-with-the-console), run Voice Lab separately or configure a remote endpoint. Speech output works before microphone enrollment. The console selects **Drama 3** when the local server is ready or a remote endpoint is configured. The browser remembers your choice in the speaker menu, including when you turn speech off. The warm-up button synthesizes a short phrase without playing it. The console reports the time to the first text and audio packets.
2. Start the [microphone console](docs/live-voice.md) without `--no-mic` and record three samples on the profile page. Say “Jarvis” once, alone or with your first request. If you say just the name, the console acknowledges it and waits for your request. You can continue without repeating the name for three minutes after each spoken turn. A verified new request interrupts the previous answer. You can also press the stop button to cancel a turn.

## Optional Voice Lab user service

After setting up [Voice Lab](docs/drama3.md#systemd-user-service), install the systemd user unit from the checkout.

```bash
uv run holostark service lab
systemctl --user daemon-reload
```

The installer replaces the unit without starting or enabling it. Keep local settings in `systemctl --user edit holostark-drama3` overrides. If you move the checkout, rerun these commands and restart the service.

## Extend the pipeline

| Layer | Interface | Included implementation |
|---|---|---|
| Recognition and speaker matching | [IRecognitionProvider, ISpeakerProfile](src/asr/mask.py) | GigaAM v4, WeSpeaker |
| Agent harness | [IAgentHarness](src/harness/mask.py) | Direct, Codex CLI, Hermes Agent |
| Model protocol | [ILLMProvider](src/llm/mask.py) | OpenAI-compatible Chat Completions, Anthropic Messages |
| Speech | [ISpeechProvider, IVoiceEngine](src/tts/mask.py) | Drama 3 PCM stream and Voice Lab |
| Python workers | [IAgent](src/holostark/agent.py), [LocalAgent](src/holostark/sdk/runtime.py) | One-pass workers, persistent pause, Telegram channel reader |
| Read-only health | [IMonitor](src/holostark/hub/monitoring.py) | Bounded observations, metrics and findings |
| Agents | [IAgentRuntime, IAgentRegistry](src/holostark/agents.py) | Bounded jobs, local controls, workspace reports |
| Application | [IRegistry, IOutput, IEventSink, IDisplay](src/holostark/mask.py) | Factory registry, WebSocket, optional event export, project screen |

Use `HOLOSTARK_PLUGINS` to register a trusted Python module without editing the console or the dialogue loop. See the [provider example and protocol](docs/holostark.md). The web client selects registered IDs only.

The [Jarvis v2 detector](docs/live-voice.md#microphone-settings) listens for the name at the start of speech. The console verifies the speaker before transcribing each command. See the [voice activation checklist](TODO.md#voice-activation) for the remaining evaluation work.

## Data flow

The default microphone path runs locally. The selected assistant receives verified voice requests, including follow-ups while the conversation window is open, or explicitly typed messages together with the recent conversation. The Codex adapter disables shell commands. Web search and workspace reads are opt-in. When configured, search queries and requested board details can be sent to Codex. Hermes can run tools and retain data according to its gateway profile. Use a restricted profile for voice. Selected speech providers receive answer phrases. Speaker verification is a convenience filter and can make mistakes.

The console binds to loopback. Keep the ports private. Voice Lab stores synthesis jobs locally. Weights, references, profiles, credentials and generated audio are excluded from Git. Bring your own reference audio with permission to use it.

## Tests

```bash
uv run --locked --group dev python -m pytest -q
```

Run the browser logic tests with `node --test tests/*.mjs` on Node.js 22 or later. The Python tests use mock providers. Optional local integration checks run when their CPU models and fixtures are available.

## License

HoloStark uses the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE). Section 2 excludes Anthropic and related parties defined there.

Third-party dependencies and downloaded models retain their own licenses. The [Jarvis v2 weights](docs/live-voice.md) are licensed under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/).
