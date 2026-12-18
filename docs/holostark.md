# HoloStark streaming conversations

[Voice console](http://127.0.0.1:8097/) · [Voice profile](http://127.0.0.1:8097/profile) · [Voice Lab](http://127.0.0.1:8095/) · [HoloStar dashboard](http://127.0.0.1:8097/#board)

## How a turn works

The FastAPI application in [app.py](../src/holostark/app.py) calls [`build_registry()`](../src/holostark/registry.py) to register provider factories. The console reads the provider names from `GET /api/status` without loading the models. Drama 3 is the built-in speech provider.

```text
Keyboard ─────────────────────────────────────────────────────────────┐
Microphone → Echo cancellation → VAD → GigaAM → WeSpeaker → Wake word ┤
                                                                      ↓
                                                                Conversation
                                                                      ↓
                                                               ITextProvider
                                                                      ↓
Browser ←─────────────────────────────────────────────────────── Text deltas
   ↑                                                                  ↓
   └── PCM16 audio ← ISpeechProvider ← Bounded queue ← Complete phrases
```

Each WebSocket connection owns one [`Conversation`](../src/holostark/conversation.py). As text arrives, the server sends it to the browser and queues complete phrases for synthesis. The browser keeps receiving text if synthesis fails.

A new request cancels the previous turn. Cancellation closes the provider streams, stops the Codex process and clears the browser's audio queue. Only completed turns enter the conversation history.

## Configuration

Run `uv run holostark doctor` to inspect the host. The launcher uses its own Python environment for every server. Set environment variables before starting the console. See the setup guides for [Drama 3](drama3.md), [microphone input](live-voice.md) and [HoloStar](../tools/holostar/README.md).

| Variable | Purpose and default |
|---|---|
| `HOLOSTARK_HOME` | Workspace for models, data and output. Defaults to the checkout for editable installs and a per-user data directory for wheels. |
| `LIVE_VOICE_PORT` | Console port. Defaults to `8097`. |
| `HOLOSTARK_MIC` | Set to `off` to skip microphone models. The default is `auto`. |
| `HOLOSTARK_CODEX_BIN`, `HOLOSTARK_CODEX_MODEL`, `HOLOSTARK_CODEX_EFFORT` | Codex executable, model and reasoning effort. Defaults to `codex`, the CLI's configured model and `low`. |
| `HOLOSTARK_DRAMA3_BASE_URL` | audio.cpp URL including `/v1`. Defaults to `http://127.0.0.1:18095/v1`. Set `DRAMA3_NATIVE_PORT` to change the default local port. |
| `HOLOSTARK_DRAMA3_MODEL` | Model ID sent to audio.cpp. Defaults to `drama-3`. |
| `HOLOSTARK_DRAMA3_VOICE` | Reference ID. Defaults to the first nonempty entry in `DRAMA3_REFERENCES` or `0011`. |
| `HOLOSTARK_DRAMA3_API_KEY` | Optional bearer token for an authenticated speech server. |
| `HOLOSTARK_PLUGINS` | Comma-separated list of trusted Python modules to import. |

The [Codex adapter](../src/llm/codex.py) starts [Codex App Server](https://developers.openai.com/codex/app-server/) over standard input and output in a temporary directory. It streams visible reply text from `item/agentMessage/delta` events. Each turn uses a read-only thread with shell access, MCP servers, plugins, hooks and delegation disabled. The adapter rejects requests for actions. Other Codex sessions can still use their own HoloStar hooks.

## Add a provider

Each package defines its interfaces in `mask.py`. Implement the relevant interface and register a factory that takes no arguments. The server calls the factory on demand. Keep endpoints and credentials in the server configuration.

For example, to offer a second voice on the same Drama 3 server, register reference `0012` in audio.cpp and create `local_voice.py` at the repository root.

```python
from src.holostark.mask import IRegistry
from src.tts.streaming import Drama3Provider


class SecondReference(Drama3Provider):
    @staticmethod
    def voice_id() -> str:
        return "0012"


def register(registry: IRegistry) -> None:
    registry.add("speech", "second", "Drama 3 · 0012", SecondReference)
```

Start the console with the plugin enabled, then reload the page and select **Drama 3 · 0012** in the speech output menu.

```bash
HOLOSTARK_PLUGINS=local_voice uv run holostark run
```

A provider ID must be unique within its type and match `[a-z0-9_-]{1,48}`. The registry reserves `off` for disabling speech. Only load trusted modules. Both the import and the factory run inside the server process.

### Provider interfaces

- **Speech** (`"speech"`) implements [`ISpeechProvider`](../src/tts/mask.py). Set `sample_rate` to an integer from 8,000 to 96,000 Hz. The async generator `stream(text)` yields nonempty blocks of mono, signed, little-endian PCM16. Each block must contain whole samples. Voice Lab uses `IVoiceEngine` for synthesis jobs and reference comparisons.
- **Text** (`"text"`) implements [`ITextProvider`](../src/llm/mask.py). The async generator `stream(messages)` yields only new, visible answer text. Filter out reasoning, progress updates and tool results in the adapter.
- **Recognition** (`"asr"`) implements [`IRecognitionProvider`](../src/asr/mask.py). A dedicated worker calls `start()`, passes mono 16 kHz float32 samples to `push(samples)` and reads the final transcript from `finish()`. Release the session in `close()`. The server still checks the speaker and wake word.

To replace speaker verification, set the `profile_factory` argument of `create_app` to a function that accepts a path and returns an [`ISpeakerProfile`](../src/asr/mask.py). To change how the server reports activity, set `events` to a zero-argument factory that returns an [`IEventSink`](../src/holostark/mask.py).

Release resources in a `finally` block inside each generator. Use `src.holostark.errors.ProviderError` for messages that are safe to show in the browser. Keep credentials and request bodies out of error messages.

## WebSocket protocol

Read the token from the `voice-token` meta tag on `/` and open a same-origin WebSocket to `/dialogue`. Within five seconds, send the token and the provider IDs listed by `GET /api/status`. For a text-only session, replace the placeholder in this example with the page token.

```json
{"token":"<page-token>","text":"codex","speech":"off","asr":"gigaam"}
```

Omitting a provider field selects the first registered factory of that type. Use `"speech":"drama3"` for spoken replies. Wait for `ready` before sending commands.

| Client message | Server behavior |
|---|---|
| `{"type":"ask","text":"Hello"}` | Sends `turn`, a sequence of `delta` events, `text_done` and finally `done`. |
| `{"type":"mic","source":"browser"}` | Sends `listening`. The client then streams binary mono PCM16 frames at 16 kHz and receives `meter` and `result` events. |
| `{"type":"mic","source":"windows"}` | Captures microphone input and system playback through WASAPI on the host. |
| `{"type":"mute"}` | Stops microphone capture and sends `muted`. |
| `{"type":"cancel"}` or `{"type":"reset"}` | Sends `cancelled`. A reset also clears conversation history. |

The first `audio` event gives the sample rate in `rate`. Binary audio frames can then arrive between text events. Clear queued audio on each new `turn`. A synthesis failure produces a `speech_error` event. To warm up a voice separately, send `POST /api/warmup?speech=ID` with the page token in the `X-Voice-Token` header.

## Data flow

Each connection keeps up to six completed user and assistant exchanges in memory. The built-in GigaAM and WeSpeaker providers process audio locally. The text provider receives typed messages or verified voice requests along with recent conversation history. The speech provider receives phrases from the answer. HoloStar receives only turn status metadata. Keep the server ports private.
