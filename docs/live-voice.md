# Voice input

HoloStark can send microphone audio or a WAV file to a recognizer you choose. The assistant, recognition, activation, speaker verification and [speech output](speech.md) have separate settings. The base install works with just text. The launcher leaves model files and inference processes under your control.

## Install the microphone dependencies

From the repository root in an active virtual environment, run `uv pip install '.[stt]'`. The extra includes NumPy for signal processing and soxr for file resampling. The browser handles capture on Linux, macOS, WSL and Windows. No GPU is required by these clients.

1. Start a service that implements [audio transcription](https://developers.openai.com/api/reference/resources/audio/subresources/transcriptions/methods/create) or register a [recognition plugin](#custom-providers). A chat completions endpoint alone cannot transcribe a WAV file.
2. Copy the `voice.stt` section from [voice.example.yaml](../configs/voice.example.yaml) into `configs/console.local.yaml`. Keep your existing harness, board and other settings. If you have a `voice` block already, put `stt` inside it.
3. Enter the service's API root and model ID. Run `holostark run`, open [Assistant](http://127.0.0.1:8097/#voice), click the microphone, grant browser permission and say one sentence. After a short pause the microphone turns off and the assistant receives the transcript.

```yaml
voice:
  stt:
    provider: openai_compatible
    base_url: http://127.0.0.1:9000/v1
    model: your-transcription-model
    # language: ru
    # api_key: "${STT_API_KEY}"
```

The HTTP client sends `POST /audio/transcriptions` relative to `base_url`. It uses multipart fields `model`, optional `language` and `file` (mono PCM16 WAV, 16 kHz). The response must be JSON with a string `text`. The server sees the complete utterance, including any wake name. Configure keys as environment variable references. The client sends them as Bearer tokens. Use HTTPS for remote endpoints.

## Microphone settings

| Settings under `voice` | What happens when you click the microphone |
|---|---|
| No recognizer | The console hides microphone controls. Typed chat and configured TTS remain available. |
| `stt` only | Manual mode records one phrase per click. No wake name or enrollment is required. |
| `stt` and `wake_name` | The recognizer receives **every** detected phrase while listening. The console checks the leading words in the transcript before routing a command. |
| `stt` and `wakeword` | A detector receives up to the first 1.75 seconds. Only a hit admits the full phrase to recognition, except during an active follow-up window. |
| Any input mode plus `speaker` | Each command must first pass the configured speaker check. [Enroll](#enroll-your-voice) before using the microphone. |

These modes also work with a registered `asr` plugin in place of `voice.stt`. The server picks the detector and speaker encoder. Registering a detector alone leaves activation unchanged.

**For a detector service**, add this block under `voice` next to `stt`. The URL points to the exact operation, including any required trailing slash. This is a small HoloStark-specific protocol.

```yaml
  wakeword:
    provider: http
    base_url: http://127.0.0.1:9002/detect
    # api_key: "${WAKE_API_KEY}"
  wake_name: "Окей Луна"
  follow_up_seconds: 0
```

The detector receives `POST` with `Content-Type: audio/wav` and a mono PCM16 WAV at 16 kHz. Return JSON such as `{"detected":true,"score":0.97}`. The boolean `detected` is required. An optional numeric `score` must be between 0 and 1. Set the keyword and sensitivity on the detector. An error stops that recording and leaves text chat usable. A miss never falls back to full transcription.

With a detector, the optional `wake_name` supplies the UI hint and helps recognize local commands such as “Окей Луна, стоп”. A detector hit can admit a transcript that omits the name. For name-only activation, omit `wakeword` and set `wake_name` to one or more words. The match ignores case and punctuation.

### Continue without repeating the name

After an activated request, the next phrases can go straight to STT for `voice.follow_up_seconds` (default 180, range 0–900). A voice turn renews the window. A configured speaker check still runs. Set the value to `0` to require activation each time. Manual input always ends after one phrase. With a positive follow-up window the microphone stays on until muted or disconnected, even after the window expires. Other listening sessions have a 120-second limit.

Say “Подожди” to interrupt and keep the window open or “Стоп” to close the window. **Mute** stops capture. An HTTP request already sent may finish at its service. A late detector result cannot start transcription after mute.

Use `microphone.enabled: false` in YAML or `holostark run --no-mic` for one launch to disable capture. Adjust `microphone.minimum_db` (default −44 dBFS, range −80 to −10) to set the local energy threshold. A less negative value rejects quieter sounds. The gate uses frame level and silence, so background noise can still trigger it. A phrase is bounded to about 13 seconds. Test in your room before enabling extended listening.

## Transcribe a WAV file

```sh
holostark transcribe recording.wav --config configs/console.local.yaml
holostark transcribe recording.wav --asr stt
```

This sends a recording directly to the chosen recognizer, even with microphone capture disabled. The command skips the detector, speaker profile, assistant and TTS. Use 16-bit mono or stereo PCM WAV. HoloStark mixes stereo to mono and resamples to 16 kHz. The HTTP client accepts up to ten minutes per file. `--asr ID` overrides `HOLOSTARK_DEFAULT_ASR`. The default is the first registered recognizer. An unknown ID fails without sending audio to another provider.

## Custom providers

Install an importable Python module in the same environment and set `HOLOSTARK_PLUGINS` to its name. Separate multiple names with commas. Only load trusted code. The module runs in the console process and receives audio. Implement only the [interfaces](../src/holostark/stt.py) you need.

```python
# local_audio.py
from my_audio_package import Detector, Encoder, Recognizer


def register(registry):
    registry.add("asr", "offline", "Local STT", Recognizer)
    registry.add("wake", "keyword", "Local wake word", Detector)
    registry.add("speaker", "owner", "Local speaker", Encoder)
```

Select `voice.wakeword: keyword` and `voice.speaker: owner` to use these plugins. With a single recognizer you can omit `voice.stt`. Python factories take no arguments. The reader passes mono float32 at 16 kHz. For other service formats, implement `IRecognitionProvider` or `IWakeDetector`. For speaker embeddings, supply an `ISpeakerEncoder` with a stable `encoder_id`, an integer `dimensions` and a callable returning a finite unit vector of that size. Change the ID whenever embeddings become incompatible. See [provider interfaces](holostark.md#provider-interfaces).

## Enroll your voice

With a speaker encoder configured, open [Profile](http://127.0.0.1:8097/profile). Check the displayed recognizer, then read three Russian prompts as shown. Enrollment sends these samples to that recognizer to check the text before updating your profile. The built-in profile stores embeddings and settings in `outputs/live_voice/profile.json` under `HOLOSTARK_HOME`. Protect this file as personal data. A plugin or remote service may have its own retention policy. The noise test skips recognition and wake detection.

The microphone is unavailable if the selected speaker encoder or detector cannot be loaded. A changed encoder may require a new profile. Back up the existing profile before moving it aside. Speaker matching is a convenience filter and can make mistakes.

## Optional Windows capture

The browser is sufficient for ordinary dictation. For WASAPI loopback capture on Windows or WSL, provide your own SpeexDSP library. Set `HOLOSTARK_SPEEX_LIBRARY` to its path or place `libspeexdsp.dll` (native Windows) or `libspeexdsp.so.1` (WSL) in `HOLOSTARK_HOME/lib`. Run `holostark setup capture` to check devices. WSL requires `py.exe` and `wslpath` and installs helper dependencies into an isolated Windows target on explicit setup. On native Windows install `.[stt,capture]` for WASAPI support. The console offers Windows capture only when the library and devices are available.

## Migrating an existing install

- Remove `microphone.auto_setup` and `microphone.wake_word`. The YAML validator rejects retired fields. The [previous guide](https://github.com/xpatronum/holostark/blob/bccd33c3abde8a2bf54fe1e75ae2ebbee1b7c80c/docs/live-voice.md) describes the earlier runtime.
- Replace `holostark setup stt`, `setup mic` and `setup voice` with the package extra and an explicit provider. Existing weights and environments stay on disk. A clean virtual environment keeps old packages separate.
- If you relied on speaker checks, configure a compatible encoder and enroll before enabling capture. Without `voice.speaker` or an injected profile, **any nearby speaker** can use an active microphone.
- Run `holostark doctor` to check local dependencies. `GET /api/status` shows registered labels, microphone availability and activation mode. Service connectivity is tested when used. See [speech output migration](speech.md#moving-from-the-bundled-runtime) for the independent TTS changes.
