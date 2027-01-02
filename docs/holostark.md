# HoloStark streaming conversations

[Voice console](http://127.0.0.1:8097/) · [Voice profile](http://127.0.0.1:8097/profile) · [Speech services](speech.md) · [Project screen](http://127.0.0.1:8097/#board)

## How a turn works

The FastAPI application in [app.py](../src/holostark/app.py) calls [`build_registry()`](../src/holostark/registry.py) to register provider factories. The console reads the provider names from `GET /api/status` without contacting the HTTP voice services. Voice controls appear when their providers are available. The [base install](../README.md#choose-an-installation) works with text alone.

```text
Keyboard ───────────────────────────────────────────────────────────┐
Microphone → Level gate → [Speaker check] → [Wake detector] → STT ──┤
                                                                    ↓
                                                              Conversation
                                                                    ↓
                                                             IAgentHarness
                                                                    ↓
Browser ←───────────────────────────────────────────────────── Text deltas
   ↑                                                                ↓
   └── PCM16 audio ← ISpeechProvider ← Bounded queue ← Complete phrases
```

By default the console needs no audio services. Add `voice.stt` for one phrase per click. Optional gates run on the microphone worker. With `voice.wake_name` alone, the name check happens **after** STT. A selected detector must accept the prefix **before** transcription, except during an active follow-up window. See [input modes and privacy](live-voice.md#microphone-settings).

Each WebSocket connection owns one [`Conversation`](../src/holostark/conversation.py). As text arrives, the server sends it to the browser and queues complete phrases for synthesis. The browser keeps receiving text if synthesis fails.

A new request cancels the previous turn. Cancellation closes the streams and clears the browser's audio queue. The Codex harness stops its child process. The Hermes harness requests a stop for an active run when its ID is available.

The [speech pipeline](../src/holostark/speech.py) runs independently. If the queue fills or a timeout expires, the console stops speech for that reply and continues displaying text. Set the optional top-level `speech` section in the [console YAML](../configs/codex.example.yaml) to change these defaults.

| Key | Default | Meaning |
|---|---:|---|
| `queue_size` | 24 | Pending phrases per reply |
| `first_timeout` | 30 s | Wait for the first PCM block of each phrase |
| `chunk_timeout` | 10 s | Wait for each subsequent block |
| `drain_timeout` | 120 s | Total wait for remaining speech after `text_done` |

## Choose an assistant

Select one built-in harness for the console. The harness controls how a turn runs. The direct harness also needs a model protocol. Codex and Hermes use their own model settings.

| Example | What to set before starting |
|---|---|
| [Local LLM](../configs/local-llm.example.yaml) | Start a Chat Completions server. Enter its API base URL and served model ID. |
| [OpenAI](../configs/openai.example.yaml) | Set `OPENAI_API_KEY` and select a Chat Completions model that accepts `max_tokens`. |
| [Anthropic](../configs/anthropic.example.yaml) | Set `ANTHROPIC_API_KEY` and choose a Messages model. |
| [Codex](../configs/codex.example.yaml) | Sign in to the local CLI. Optional YAML model and effort settings override their environment defaults. |
| [Hermes](../configs/hermes.example.yaml) | Start the [Hermes API server](https://hermesagent.com/docs/user-guide/features/api-server) with a restricted profile and set `HERMES_API_KEY` to its API key. |

Copy an example to `configs/local.yaml`, which Git ignores. Adjust the settings, then start the console.

```sh
uv run --locked holostark run --no-mic --config configs/local.yaml
```

The CLI resolves relative paths from the current directory. `--config` takes precedence over `HOLOSTARK_CONFIG`. Without either setting, the launcher reads `configs/console.local.yaml` in the workspace if present. The defaults use Codex with voice input and output disabled. Restart the console to reload the file. Invalid settings or missing referenced keys stop startup.

Use `api_key: ${NAME}` to read a key from the server environment or `api_key: null` for an unauthenticated local server. Only `api_key` supports expansion. Keep secrets out of YAML and use HTTPS for remote endpoints. The browser receives registered IDs and labels. It cannot change endpoints, keys or model options.

### Direct mode and memory

```yaml
history_turns: 6
harness:
  type: direct
llm:
  type: openai_compatible
  base_url: http://127.0.0.1:8000/v1
  model: Qwen/Qwen3-32B
  api_key: null
```

For each turn, `Conversation` builds a fresh snapshot of the system instruction, recent user/assistant pairs and the new message. [DirectHarness](../src/holostark/harness/direct.py) sends it through one `ILLMProvider` call. It streams visible reply text and has no tool loop or persistent memory. The [OpenAI-compatible adapter](../src/holostark/llm/openai_compatible.py) posts to `/chat/completions` under `base_url`. This works with [vLLM](https://docs.vllm.ai/en/stable/serving/online_serving/) and other servers that implement streaming Chat Completions. Use `llm.extra_body` for server-specific options such as chat template arguments. The [Anthropic adapter](../src/holostark/llm/anthropic.py) posts to `/messages` with the system prompt in a separate field.

`history_turns` accepts 0 to 50 completed exchanges and defaults to 6. The server commits an exchange at `text_done`. Interrupting a partial answer discards it. Stopping playback after that point keeps the complete text. Changing the recognizer or voice preserves the conversation. Changing the assistant, starting a new conversation or disconnecting clears local context. Set the limit to 0 to send only the system instruction and the current request.

### Spoken progress

With speech enabled, HoloStark can speak one short introduction while you wait for an answer. The introduction stays out of the transcript, screen and subsequent conversation history. A bare wake word always uses the local `wake_reply` or `repeat_wake_reply` and skips both models.

| `speech.cue_provider.mode` | How the introduction is written |
|---|---|
| `same_turn` (default) | Codex writes a marked `commentary` message before using tools. The main turn includes this work. Harnesses without a cue channel stay quiet unless you configured fixed phrases. |
| `parallel` | A separate text model runs alongside any main harness. This can consume a second provider's quota. |
| `disabled` | Skip all progress speech, including older fixed phrases. Wake acknowledgements and answers still work. |

The [default settings](../configs/codex.example.yaml) use relative weights. A draw of `silence` skips the request for an introduction. The other styles guide the wording. A weight of 25 out of 100 for `joke` means the model gets that prompt on a quarter of draws. It can still skip the introduction for simple or sensitive questions.

```yaml
speech:
  cue_provider: {mode: same_turn}
  model_cues: {silence: 40, neutral: 15, detail: 20, joke: 25}
  waiting_delay: 4.5
  # Override any of neutral, detail or joke with a style instruction.
  cue_prompts:
    detail: "Коротко назови, какие данные стоит сверить."
```

A tool start or the expiry of `waiting_delay` makes the introduction eligible for playback. The delay runs from the start of the request. If the second model is still working, its line can play when ready. The first answer text cancels unfinished generation and any cue that has not produced audio yet. An audible cue finishes before the answer audio so the voices do not overlap. Text continues streaming. Interrupting the turn cancels both. `cue_timeout` limits synthesis of the optional introduction in seconds.

Older configurations with explicit `web_reply`, `board_reply` or `waiting_reply` keys and no `model_cues` or `cue_provider` keep their configured phrases. Remove those three keys to switch to the new defaults. In `same_turn` mode, `model_cues: null` selects only the configured fixed phrases. Set `preload_cues: true` to let a plugin prepare fixed phrases in advance. The HTTP speech client always waits for an explicit request. HoloStark never caches generated introductions.

#### Parallel voice cues

Start an OpenAI-compatible server and replace the example URL and model ID below with its settings. Merge this section into `configs/console.local.yaml` and restart the console. Keep your main `harness` and any top-level `llm` unchanged.

```yaml
speech:
  cue_provider:
    mode: parallel
    timeout: 3
    llm:
      type: openai_compatible
      base_url: http://127.0.0.1:8000/v1
      model: your-served-model
      max_tokens: 48
  waiting_delay: 0.5
```

The nested `llm` supports the same OpenAI-compatible and Anthropic protocols as [direct mode](#choose-an-assistant). For authentication, use `api_key: ${CUE_API_KEY}` in that block and supply the key in the server environment. A separate local endpoint can still compete with the main model for compute.

When speech is on and the style draw selects an introduction, HoloStark sends **the current typed or verified spoken request** and a style instruction to the second model. This happens before the answer is ready, even for requests that finish quickly. The second model receives no prior turns, tool results or workspace snapshot. Cancellation cannot recall data already sent.

`timeout` bounds model generation in seconds. A timeout, failed request, unmarked output or repeated line leaves the turn quiet. The console accepts a marked phrase of at most seven words and 72 characters. This format check cannot verify that a claim is true. Choose a model that can follow the instruction to avoid reporting results. Tune the writing instruction with `speech.cue_prompts.parallel`. The adapter adds the output format.

### Agent runtimes

The [Codex harness](../src/holostark/harness/codex.py) starts [Codex App Server](https://developers.openai.com/codex/app-server/) over standard input and output in a temporary directory. It streams visible reply text from `item/agentMessage/delta` events. Each turn uses a read-only thread with shell access, MCP servers, plugins, hooks and native delegation disabled. Enable [HoloStark delegation](agents.md) separately to assign jobs through the console. The harness never grants approvals. Optional capabilities include web search, read-only workspace queries and [Python analysis in a separate container](workspace.md#python-charts-on-request).

The [Hermes harness](../src/holostark/harness/hermes.py) starts a fresh `POST /v1/runs` with the current input and local history, then reads `GET /v1/runs/{id}/events`. The gateway profile controls tool access and may retain data independently of the console. Review that profile before enabling the microphone. HoloStark never grants approval. On an approval request it reports the event, requests `POST /v1/runs/{id}/stop` and ends the turn. Stopping remote work depends on gateway availability and receipt of the run ID. It cannot undo completed actions.

Hermes receives at most one stop request per run. For a pending stop, HoloStark polls `GET /v1/runs/{id}` until a terminal status arrives or `harness.stop_timeout` expires (default 3 seconds for the stop and status checks together). Cancelling during run creation allows up to that much additional time to recover the run ID. If the outcome remains uncertain, check the run in Hermes before repeating any action with side effects.

## Configuration

Run `uv run holostark doctor` to inspect the host. Set environment variables before starting the console. See the setup guides for [speech services](speech.md) and [microphone input](live-voice.md).

| Variable | Purpose and default |
|---|---|
| `HOLOSTARK_HOME` | Workspace for settings, profiles and output. Defaults to the checkout for editable installs and a per-user data directory for wheels. |
| `HOLOSTARK_CONFIG` | Optional console YAML path. The default harness is Codex. |
| `LIVE_VOICE_PORT` | Console port. Defaults to `8097`. |
| `HOLOSTARK_MIC` | Set to `off` to disable microphone input. Otherwise the YAML settings apply. |
| `HOLOSTARK_DEFAULT_ASR` | Preferred recognizer ID for the console and file transcription. |
| `HOLOSTARK_SPEEX_LIBRARY` | Optional SpeexDSP path for Windows echo cancellation. |
| `HOLOSTARK_CODEX_BIN`, `HOLOSTARK_CODEX_MODEL`, `HOLOSTARK_CODEX_EFFORT` | Codex executable, model and reasoning effort. Defaults to `codex`, the CLI's configured model and `low`. |
| `HOLOSTARK_PLUGINS` | Comma-separated list of trusted Python modules to import. |

## Add a provider

Import the agent SDK and the voice contracts from the public package. They are available in the base install and load no audio libraries.

```python
from holostark.agents import LocalAgent
from holostark.stt import IRecognitionProvider, ISpeakerEncoder, ISpeakerProfile, IWakeDetector
from holostark.tts import ISpeechProvider, IVoiceEngine
```

Use `holostark.stt` and `holostark.tts` for the public contracts. If a plugin imports internal modules through `src.asr.mask` or `src.tts.mask`, update those imports before installing the new wheel. The `stt` extra provides the console's microphone worker. A plugin that streams PCM from its own service can register an `ISpeechProvider` using only the base package.

Implement the relevant interface and register a factory that takes no arguments. The server calls the factory on demand. Keep endpoints and credentials in the server configuration.

For example, create an importable module named `local_voice.py` that registers your implementation of `ISpeechProvider`. In this example `MyVoice` belongs to your installed provider package.

```python
from my_provider import MyVoice


def register(registry):
    registry.add("speech", "narrator", "Narrator", MyVoice)
```

Set `HOLOSTARK_PLUGINS=local_voice` in the console's environment, restart the console and choose **Narrator** in the speech output menu. You can also [configure a supported endpoint directly](speech.md).

A provider ID must be unique within its type and match `[a-z0-9_-]{1,48}`. The registry reserves `off` for disabling speech. Only load trusted modules. Both the import and the factory run inside the server process.

### Provider interfaces

- **Speech** (`"speech"`) implements [`ISpeechProvider`](../src/holostark/tts/__init__.py). Set `sample_rate` to an integer from 8,000 to 96,000 Hz. The async generator `stream(text)` yields nonempty blocks of mono, signed, little-endian PCM16. Each block must contain whole samples. The separate `IVoiceEngine` interface remains available for external batch tools.
- **Model** (`"text"`) implements [`ILLMProvider`](../src/holostark/llm/mask.py). The async generator `stream(messages)` yields only new, visible answer text. Filter out reasoning, progress updates and tool results in the adapter. The registry wraps these plugins in `DirectHarness`. Existing `ITextProvider` plugins still work.
- **Harness** (`"harness"`) implements [`IAgentHarness`](../src/holostark/harness/mask.py). The server creates one instance per connection. Its `stream(AgentRequest)` async generator yields `TextDelta` for the answer and ends a successful turn with one `TurnCompleted`. A harness with a separate user-facing commentary channel can set `supports_voice_cues = True`. When `request.cue_prompt` is present, emit at most one `VoiceCue` before tools or answer text. Never forward reasoning or tool output as a cue. Use `ToolStarted`, `ToolCompleted`, `SubagentStarted` and `ApprovalRequired` for activity. Implement `cancel()` to interrupt remote work and `close()` to release connection resources. Model and harness IDs share one selector.
- **Spoken introductions** use [`IVoiceCueProvider`](../src/holostark/cues.py). Inject one through `Conversation(cue_provider=...)`. Its synchronous `plan(query, style)` returns a `CuePlan` with either a main-turn prompt, an async generation callback or neither. Keep network I/O inside the callback, bound its runtime and propagate cancellation.
- **Recognition** (`"asr"`) implements [`IRecognitionProvider`](../src/holostark/stt.py). A dedicated worker passes mono 16 kHz float32 samples to `push(samples)` and reads the final transcript from `finish()`. When a speaker profile is present the console calls `start_verified()` for a verified initial request and `start_follow_up()` for a verified continuation. Both default to `start()`, which is also used for file transcription, enrollment and input without a speaker profile. Implement `close()` to release resources.
- **Wake word** (`"wake"`) implements [`IWakeDetector`](../src/holostark/stt.py). Select the registered ID in `voice.wakeword`. The worker calls `reset()`, passes up to 1.75 seconds of 16 kHz mono float32 audio and collects `Detection` values from `push()` and `finish()`. A configured detector must approve new requests. The browser cannot select it or assert a hit.
- **Speaker encoder** (`"speaker"`) implements [`ISpeakerEncoder`](../src/holostark/stt.py). Set `voice.speaker` to the registered ID. The local profile stores embeddings tied to that encoder. See [custom providers](live-voice.md#custom-providers).

To replace speaker verification, set the `profile_factory` argument of `create_app` to a function that accepts a path and returns an [`ISpeakerProfile`](../src/holostark/stt.py). To change how the server reports activity, set `events` to a zero-argument factory that returns an [`IEventSink`](../src/holostark/mask.py).

Release resources in a `finally` block inside each generator. Use `holostark.errors.ProviderError` for messages that are safe to show in the browser. Keep credentials and request bodies out of error messages.

## Web search and board access

Web search works on its own. For board access, start the [bundled workspace API](agents.md#start-a-workspace). To turn on both for this checkout, put the following settings in the Git-ignored `configs/console.local.yaml` and start `uv run holostark run`. For microphone input, configure [`voice.stt`](../configs/voice.example.yaml) in the same file and run `uv run --locked --extra stt holostark run`.

```yaml
harness:
  type: codex
  web_search: live
board:
  type: workspace
```

* `harness.web_search` selects the hosted Codex search mode, either `live`, `cached` or `disabled` (default). The Codex child keeps its read-only sandbox and shell network access stays disabled. Use a CLI that supports App Server dynamic tools for board queries.
* The `type: workspace` adapter connects through the owner's Unix socket. It reads `GET /api/workspace` by default. See [compatibility settings](workspace.md#existing-holostar-service) for a pre-existing endpoint.
* Only the local console receives the projected workspace via `GET /api/board` with the page's `x-voice-token`. With the existing service the project pane requests projected status history with `?timeline=true` every four seconds while visible. Concurrent reads share a snapshot for two seconds. The native provider uses database changefeeds for the full board. A connection failure shows an offline status. The voice console remains available.
* Codex calls `read_board` on demand. An overview returns aggregate counts. Project, task and agent details are paginated in groups of 20. Depending on the question, names, identifiers, titles, owners, timestamps and states can go to Codex. Messages, reports, history, task bodies, results and private settings are excluded. Board items and web results are untrusted data. Read access grants no task or bot controls.
* Remove `board` or use `--no-board` to disable workspace reads. Other harnesses can use the visual workspace but do not receive a Codex tool.

### Review a question for the backlog

To enable manual task submission, add `backlog: true` under `board` in the local YAML and restart the console. Say “В бэклог” or click **В бэклог**. This interrupts the current turn and opens an editable copy of your latest request. The lookup does not resume if you close the draft. Choose the project and channel, review the wording and click **В очередь**. An agent in that channel can then claim the unassigned task.

Only confirmation submits the edited text and channel to `POST /api/board/backlog` using the page token. The console validates the channel and creates one task in the configured store. With `type: workspace` the console calls the workspace endpoint `POST /api/tasks` once. A timeout leaves the result uncertain, so check the board before repeating the request. The assistant has read-only access to the task queue. Long turns never submit themselves.

## Native screen

Open `/#board` for the standalone project workspace. Direct entry does not open a `/dialogue` socket. Entering the board stops microphone input and playback. The assistant remains available at `/#voice` and expands answers at `/#report`. Use `run --board` to open the project screen first or `run --no-board` to disable it. Legacy `/#workspace` and `/board/` links still work.

| Request | Behavior |
|---|---|
| “Джарвис, выведи на экран план выпуска” or “Show the plan on screen” | The server sends `{"type":"display","view":"answer"}` after `turn`. The client renders the same text stream as the chat. |
| “Покажи последний ответ” or **Развернуть** under a reply | Expands the selected answer and its most recent chart or board report. |
| “Открой аналитику” | Opens the [interactive summary](workspace.md#voice-and-charts) from the assistant without starting a model turn. |
| “Открой доску” or “Покажи задачи” | Opens the full workspace or its task columns. Select a channel in the sidebar to narrow the view. |
| “Покажи агентов” | Shows stored agent cards when the workspace is connected, otherwise shows launches for the current turn. |
| “Покажи запуски” with the workspace enabled | Shows up to 50 recent launches for the current turn. A launch with a channel ID opens that channel. |
| “Открой экран” | Opens the standalone project screen. Use browser history to return to the conversation. |

The console gets keyboard shortcuts from `GET /api/status`. An accepted voice request or an API client using `ask` for a shortcut receives `navigate` with view `screen`, `last`, `agents` or `voice`. A connected workspace adds `workspace`, `tasks`, `roster` and `analytics`. These actions leave the current turn and history intact. Only a harness that reports launches can populate the list. The optional Codex delegation tool reports the channel and short title. Launches from other harnesses without a channel are informational.

A harness can emit a `ScreenReport` during a turn. In the assistant view the console attaches the last report to the reply when it receives `text_done`. Reports from an unfinished turn are discarded on cancellation. See [charts and board reports](workspace.md#voice-and-charts).

A harness can present separate plain text while giving a short spoken reply. In its `stream` method, yield the following events.

```python
from holostark.harness.mask import ScreenCard, TextDelta, TurnCompleted

yield ScreenCard("Release plan", "1. Run checks\n2. Review results")
yield TextDelta("The plan is ready.")
yield TurnCompleted()
```

A `ScreenCard` produces `display` with view `card`, title (1–120 characters) and text (1–8000). The card replaces the previous result and stays out of speech and model history. Always include a visible text reply. The screen renders plain text and never executes markup or instructions in model output. **Новый диалог** clears the screen. Each tab has its own session.

The application constructor accepts `create_app(display_factory=HoloStar, start_on_display=True)`. Supply an [IDisplay](../src/holostark/mask.py) implementation that takes the socket output, or pass `display_factory=None` to disable the screen. The default [implementation](../src/holostark/display.py) interprets explicit requests and sends presentation events. The [browser view](../src/holostark/ui/display.js) owns rendering and navigation.

## WebSocket protocol

Read the token from the `voice-token` meta tag on `/` and open a same-origin WebSocket to `/dialogue`. Within five seconds, send the token and the provider IDs listed by `GET /api/status`. For a text-only session, replace the placeholder in this example with the page token.

```json
{"token":"<page-token>","harness":"codex","speech":"off"}
```

For voice input check `microphone`, `activation` (`manual`, `name` or `wake`), `wake_name`, `profile` and `providers.asr` in `GET /api/status`. An optional `asr` field selects a registered recognizer by ID. A `result` with `matched: null` means no speaker verification was requested. In manual mode the server sends `muted` after one phrase.

The assistant IDs come from `providers.text`. Older clients may send `text` in place of `harness` in the handshake. Omitting a provider field selects the first registered factory of that type. Use `"speech":"tts"` for the configured HTTP provider. A failed speech factory results in `ready` with `speech: "off"` and a short message. Wait for `ready` before sending commands. Codex reports `capabilities.web_search` and `capabilities.read_board` on this event.

| Client message | Server behavior |
|---|---|
| `{"type":"ask","text":"Hello"}` | Sends `turn`, a sequence of `delta` events, `text_done` and finally `done`. |
| `{"type":"mic","source":"browser"}` | Sends `listening`. The client then streams binary mono PCM16 frames at 16 kHz and receives `meter` and `result` events. |
| `{"type":"mic","source":"windows"}` | Captures microphone input and system playback through WASAPI on the host. |
| `{"type":"mute"}` | Stops microphone capture and sends `muted`. |
| `{"type":"provider","kind":"speech","key":"off"}` | Switches `speech` or `asr` while idle with the microphone off. The reply echoes the selection or returns a `provider` event with a failure `message`. |
| `{"type":"cancel"}` or `{"type":"reset"}` | Sends `cancelled`. A reset also clears conversation history. |

`cancelled` confirms local interruption. A harness with remote work can return a `StopStatus` from `cancel()`. The corresponding `remote_status` appears on `cancelled`, on the replacement `turn`, or on `error`. Values are `cancelled`, `interrupted`, `completed`, `failed` and `unconfirmed`. An unconfirmed run may still be active.

An `activity` event carries a fixed `stage` value of `tool_started`, `tool_completed`, `subagent_started` or `approval_required`. Codex may include `tool` set to `web` or `board` at the start of a lookup. Tool names and payloads stay out of speech and conversation history. An approval request ends with an `error`.

An `audio` event gives the sample rate in `rate`. A progress cue has `cue: true` and can precede the first text delta. A separate answer audio header reports `ms` from turn start. A silent voice pause returns `cancelled` with `follow_up_seconds` for the renewed window. Binary audio frames can then arrive between text events. Clear queued audio on each new `turn`. A synthesis failure produces a `speech_error` event. To warm up a voice separately, send `POST /api/warmup?speech=ID` with the page token in the `X-Voice-Token` header.

## Data flow

The [configured input services](live-voice.md#microphone-settings) receive audio according to the activation mode. The selected assistant receives typed messages or accepted transcripts along with recent conversation history. [Parallel voice cues](#parallel-voice-cues) can send the current request to a second model. The speech provider receives spoken introductions and answer phrases. The screen keeps its state in the current tab. Set `HOLOSTAR_INBOX` to an existing directory to export fixed activity and turn status metadata as JSON. This export is off by default. Resetting local context has no effect on a provider's own storage. Keep the server ports private.
