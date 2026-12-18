# HoloStark · AI Voice

HoloStark is a voice assistant with streaming text and speech. Type a message or speak into a microphone. The console displays the reply as it arrives, and [Drama 3](docs/drama3.md) starts speaking the first sentence through audio.cpp while the assistant writes the rest.

[Voice console](http://127.0.0.1:8097/) · [Voice Lab](http://127.0.0.1:8095/) · [Voice profile](http://127.0.0.1:8097/profile) · [HoloStar](http://127.0.0.1:8097/#board)

## Start with the keyboard

Use Python 3.11+ and a signed-in Codex CLI. Run these commands from the repository root in Linux or WSL.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.holostark.txt
codex login status
HOLOSTARK_MIC=off VOICE_PYTHON="$PWD/.venv/bin/python" bash scripts/run_holostark.sh
```

Open [the console](http://127.0.0.1:8097/). Keyboard mode starts with speech disabled. Type a message in English to try the assistant before loading any audio models.

The web interface and voice enrollment prompts are currently in Russian. The guides use English names for the controls.

## Enable voice

1. Follow [Drama 3 setup](docs/drama3.md) to build audio.cpp, download the GGUF weights, supply a reference WAV with its transcript and start Voice Lab. A remote audio.cpp endpoint can also be configured with `HOLOSTARK_DRAMA3_BASE_URL`.
2. Select **Drama 3** in the speech output menu, marked with a speaker icon. The warm-up button synthesizes a short phrase without playing it. The console reports the time to the first text and audio packets.
3. For microphone input, follow the [GigaAM v4 and WeSpeaker setup guide](docs/live-voice.md). Restart without `HOLOSTARK_MIC=off`, then record three samples on the profile page. Start a request with “Jarvis”. A new request that matches your voice profile interrupts the previous answer. You can also press the stop button to cancel a turn.
4. Optionally install [HoloStar](tools/holostar/README.md) to view Codex hooks, named agents and voice lifecycle events in RethinkDB.

## Optional systemd user services

After setting up [Voice Lab](docs/drama3.md#systemd-user-service) or [HoloStar](tools/holostar/README.md#systemd-user-service), pass whichever service names you need. The installer finds the checkout automatically.

```bash
python3 scripts/install_services.py holostark-drama3 holostar
systemctl --user daemon-reload
```

The installer replaces the selected user units without starting or enabling them. Keep local settings in `systemctl --user edit <service>` overrides. If you move the checkout, rerun these commands and restart the affected services.

## Extend the pipeline

| Layer | Interface | Included implementation |
|---|---|---|
| Recognition and speaker matching | [IRecognitionProvider, ISpeakerProfile](src/asr/mask.py) | GigaAM v4, WeSpeaker |
| Dialogue | [ITextProvider](src/llm/mask.py) | Codex CLI |
| Speech | [ISpeechProvider, IVoiceEngine](src/tts/mask.py) | Drama 3 PCM stream and Voice Lab |
| Application | [IRegistry, IOutput, IEventSink](src/holostark/mask.py) | Factory registry, WebSocket, HoloStar |

Use `HOLOSTARK_PLUGINS` to register a trusted Python module without editing the console or the dialogue loop. See the [provider example and protocol](docs/holostark.md). The web client selects registered IDs only.

## Data flow

The default microphone path runs locally. Codex receives verified wake-word requests or explicitly typed messages together with the recent conversation. The default Codex adapter disables shell commands and tool integrations. Selected speech providers receive answer phrases. Speaker verification is a convenience filter and can make mistakes.

The console binds to loopback. Keep the ports private. Voice Lab stores synthesis jobs locally. Weights, references, profiles, credentials and generated audio are excluded from Git. Bring your own reference audio with permission to use it.

## Tests

```bash
.venv/bin/python -m pip install -r requirements.dev.txt
.venv/bin/python -m pytest -q tests tools/holostar
```

Tests use mock providers. Optional local integration checks run when their CPU models and fixtures are available.
