# Microphone setup and speaker verification

Use the [voice profile page](http://127.0.0.1:8097/profile) to enroll your voice and test recognition against background audio. Use the [voice console](http://127.0.0.1:8097/) for a conversation. The profile page can play a fixed test reply when it recognizes you.

The interface and enrollment prompts are currently in Russian. During enrollment, read the Russian sentence on screen as written. The server checks the transcript against that sentence. This guide uses English names for the controls.

## Choose a capture mode

- **Windows** captures the microphone and the PC's playback audio through WASAPI. Choose this mode in WSL when a movie is playing through the same PC. The playback channel gives the echo canceller a reference signal. It cannot capture playback from a separate TV.
- **Browser** uses the browser's default microphone and built-in echo cancellation. This mode works without a separate Windows playback channel or the Windows capture helper.

## Install the microphone dependencies

Install uv, Git, CMake and a C++ toolchain. From the checkout, run

```sh
uv run holostark run
```

The launcher installs missing Python dependencies in the managed uv environment, builds the CPU library from a pinned [audio.cpp](https://github.com/0xShug0/audio.cpp) checkout and downloads the weights below. The default setup includes the [noncommercial Jarvis model](#microphone-settings). Use `--no-mic` to skip microphone preparation. The console starts with capture off.

The installer verifies SHA-256 before using model files. It leaves mismatched files in place and reports the problem. With the dependencies and weights installed, a normal launch reuses them without downloading models or running CMake. Set `AUDIOCPP_SRC` to use your own audio.cpp source tree with GigaAM v4 and open_wake_word support.

For advance or offline provisioning, `uv run holostark setup mic` still prepares the same weights. Add `--no-download` to skip remote weights and provide files under the [workspace](../README.md#python-environments). This flag still allows dependency installation, native source downloads and local GGUF imports.

| Source | Destination |
|---|---|
| [GigaAM v4 GGUF](https://huggingface.co/amx-community/GigaAM-v4-GGUF) | `.models/speaker-probe/gigaam-v4-rnnt-q8_0.gguf` |
| `voxceleb_resnet34_LM.onnx` from [WeSpeaker ResNet34-LM](https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/tree/f0c48c298fd835726c27956a5d617bad7115627e) | `.models/Wespeaker--resnet34/model.onnx` |
| `silero_vad_v6.onnx` from faster-whisper 1.2.1 | `.models/speaker-probe/silero_vad_v6.onnx` |
| [Jarvis v2](https://huggingface.co/justatom/holostark-jarvis-v2-gguf) | `.models/wakeword/jarvis-v2.gguf` |

### Optional WASAPI capture

For Windows playback audio, run `uv run holostark setup capture`. In WSL this uses `py.exe` and `wslpath` to install PyAudioWPatch, NumPy and soxr into an isolated folder under Windows local application data. On native Windows the same packages come from the `capture` extra in the active environment. The command lists the available devices without recording audio.

For echo cancellation, put SpeexDSP under `.models/speaker-probe/`. Use `libspeexdsp.so.1` from `libspeexdsp1` in WSL or `libspeexdsp.dll` on native Windows. Browser capture remains available without this library.

## Microphone settings

These defaults work without a config file. Put overrides in `configs/console.local.yaml` under the workspace. A microphone-only file uses the default Codex harness.

```yaml
microphone:
  enabled: true
  auto_setup: true
  wake_word:
    source: hf://justatom/holostark-jarvis-v2-gguf
    threshold: 0.94
```

- Set `enabled: false` to disable microphone preparation and input. The `--no-mic` flag and `HOLOSTARK_MIC=off` override YAML for the console.
- Set `auto_setup: false` to use a manually prepared microphone without installing anything during launch. The explicit `setup mic` and `setup voice` commands remain available.
- Set `wake_word: null` to skip the bundled detector even if already cached. The standard listener still recognizes an exact leading name in the transcript. A separately registered wake plugin takes precedence over the built-in detector.
- `threshold` controls acoustic detection and must be between 0 and 1, exclusive. Lower values can increase false activations. The speaker verification threshold is independent.
- `source` can be a public `hf://OWNER/REPOSITORY` mirror or a local file relative to the YAML file. For explicit setup, `--wake-model` overrides the source. The cached Jarvis v2 file must match SHA-256 `40437373cd176bd68407f128cc3c04c24b87b5864b767745a52836368c33b395`.

Jarvis v2 contains converted [openWakeWord](https://github.com/dscripka/openWakeWord#license) components. The weights are licensed for **noncommercial use** under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/). To avoid downloading them, disable the bundled model before the first launch.

## Compare wake detectors

Jarvis v2 is the default. To compare it with microWakeWord, copy [wake-comparison.example.yaml](../configs/wake-comparison.example.yaml) to `configs/console.local.yaml` or merge its microphone settings into your existing file. Supply a trusted streaming TFLite model at `microphone.micro_wake_word.model`. Relative paths resolve from the YAML file. For example, `../.models/wakeword/ru_jarvis.tflite` can read settings from an adjacent `ru_jarvis.json`. Personal model weights are excluded from the repository.

Leave `microphone.micro_wake_word.threshold` unset to use the manifest's adaptive thresholds. An explicit number between 0 and 1 overrides all three cutoffs. Set `microphone.default_wake` to `jarvis-v2` or `micro-wake-word` to choose the initial detector. The browser remembers an explicit selection when that detector remains available.

Automatic microphone setup includes the extra dependencies when microWakeWord is configured. To install just those dependencies manually, run `uv run holostark setup wake`. Then restart the console.

1. Choose **Источник** (source) and open **Сравнить** (compare) above the reactor. Switch off the conversation microphone if prompted. Enrollment is optional for this test.
2. Select **С именем**, click **Начать попытку** and wait for the on-screen prompt. Say “Джарвис, ты здесь?” once. Repeat with different tones and distances.
3. Switch to **Без имени** and say a similar phrase such as “Проверь сервис”. Compare detections on named trials and false triggers on unnamed trials. Cancelled or incomplete trials leave the totals unchanged.
4. Use **Сбросить** to reset the totals or **Выбрать** to choose a detector. Close the dialog and turn the conversation microphone on manually.

Every detector receives the same utterance in memory. The test stores no recording, skips voice verification and transcription, and never invokes the assistant. The results describe acoustic detection only. The full console can also recognize a name from the transcript.

## Use the console without a voice profile

Speaker verification is on by default. To skip enrollment in a private environment, set top-level `speaker_verification: false`. By default this requires the name on each new request. To allow follow-ups for 15 seconds after each voice reply, explicitly opt in with both settings below.

```yaml
speaker_verification: false
voice:
  follow_up_seconds: 15
```

**Any nearby speaker or media playback can then send requests.** An initial request still needs a wake name. During the window, even speech without the name can reach the assistant. Keep the microphone off around sensitive conversations and do not give an unverified session access to sensitive actions.

## Start the console

Stop any keyboard-only server first. Start the console without `--no-mic` and leave `HOLOSTARK_MIC` unset.

```sh
uv run holostark run
```

On Linux or WSL, you can also run the console in a detached tmux session.

```bash
tmux new-session -d -s jarvis-live 'exec uv run holostark run'
```

Once the server is ready, check its status.

```bash
curl -fsS http://127.0.0.1:8097/api/status
```

With verification disabled, `profile` is normally `null`. If verification is enabled and `profile` is `null`, check the WeSpeaker model path and the Python dependencies. Use `tmux capture-pane -pt jarvis-live` to inspect the log and `tmux send-keys -t jarvis-live C-c` to stop the server.

## Enroll your voice

Open the [profile page](http://127.0.0.1:8097/profile) in your browser. Reload it after a server restart or a device change. Opening the page leaves the microphone off.

1. Pause any background playback and select a capture mode. Sit at your usual distance from the microphone.
2. Press **Record phrase 1**, wait for the listening indicator, read the entire sentence on screen, then stay quiet for one second.
3. Repeat for the next two prompts. You can add a fourth sample with a different intonation. Each recording attempt lasts up to 25 seconds.
4. Turn on the microphone and start a short request in Russian with “Jarvis”. For example, ask whether the assistant can hear you. A voice match with the wake word at the start of the phrase ends the listening session on the profile page. If you enabled the test reply and [created the WAV file](#create-a-test-reply), the page plays it. Other speech that matches your profile appears as text.

Listening lasts up to two minutes or until the wake word and speaker checks pass. Press **Stop** to cancel the current recording. For a live answer, switch to the [voice console](http://127.0.0.1:8097/).

## Test with background audio

1. Play a movie through the PC speakers. In Windows mode, check that the background level changes with the soundtrack.
2. Press **Check background** and stay silent for 20 seconds. The counter shows false matches. Voice replies are disabled during this test.
3. If you see false matches, raise the threshold above the highest background score and try another scene.
4. With the movie still playing, turn on the microphone and allow a few seconds for echo cancellation to adapt. Try three different requests, starting a new listening session after each successful one.
5. Compare your similarity scores with the highest background score. If they overlap, move the microphone closer, check the selected devices and add another clean enrollment sample. Keep the threshold above the scores from other voices.

## How recognition works

In Windows mode, a helper process pipes microphone and playback audio into WSL as 16 kHz PCM16. SpeexDSP cancels echo. Silero voice activity detection (VAD) marks utterance boundaries. The listener buffers at most 405 frames of 32 ms per utterance in memory. With verification enabled, WeSpeaker verifies each completed utterance before GigaAM v4 RNN-T Q8_0 transcribes it on the CPU through audio.cpp. This order adds recognition time after the end of speech.

The console silently drops rejected phrases, including follow-ups and stop commands. The profile page can show diagnostic similarity scores. Noise tests never invoke recognition. In verified mode only explicit enrollment can transcribe a prompt before a profile exists.

When enabled, Jarvis v2 processes up to the first 1.75 seconds of each utterance, including audio buffered before VAD fired. It uses the same audio.cpp CPU library as GigaAM. The default detection threshold is 0.94. A hit lets the listener correct a plausible mistranscription of the leading name, such as “Джарвиш” or “Java”. When enabled, verification precedes transcription outside enrollment. The optional `verify_wake` hook on `ISpeakerProfile` defaults to `verify`. An exact leading name still works if the detector misses. In verified mode an unrelated phrase cannot trigger a command on the strength of a detector hit alone.

WeSpeaker compares the complete utterance and shorter windows against your averaged voice profile. Automatic thresholds depend on trimmed speech duration and whether a conversation is active. A manual threshold overrides both adjustments. Short, quiet or inconsistent utterances may fail verification. A provisional match during speech cannot trigger a reply. Recordings and cloned voices can fool the check. Never rely on it to authorize sensitive actions.

Developers can replace the recognizer or speaker profile through [`IRecognitionProvider` and `ISpeakerProfile`](../src/asr/mask.py). The recognizer accepts mono 16 kHz float32 samples. `push` returns the cumulative transcript and `finish` returns the final text. See the [provider guide](holostark.md#provider-interfaces).

## Continue without repeating the name

In the main console, enable the microphone and say “Jarvis” or “Jarvis, check the connection”. An isolated name starts a conversation. The default follow-up window is 180 seconds with speaker verification or zero without it. As the first turn in a new conversation it gets “Слушаю, сэр.” Later, after the window closes, an isolated name gets “Слушаю.” With speech off, the reply appears as text only. This exchange skips the agent and stays out of its history. Configure these phrases with `speech.wake_reply` and `speech.repeat_wake_reply`. The browser starts the timer after the last audio block plays or immediately when a text-only reply finishes. During the window, an accepted utterance can reach the selected provider without a wake word. With verification enabled, each follow-up must match the profile. The microphone stays on until you mute, disconnect or leave the console. When the timer expires, say the name again.

During the window, say just the name, “Подожди” or “Остановись” to interrupt silently and keep listening. A new question also replaces the current answer. “Стоп, а почему так?” is a question. With the microphone on, say “Стоп” on its own to interrupt generation or queued audio, even for a typed question. The configured speaker check also applies to interruptions.

Say “stop” or “стоп” during the window, use the interrupt button, start a new conversation or mute to close the window. Verification failures do not prolong it. Typed input cannot open a window. Reconnecting starts with no active window. The two-minute profile check on `/profile` is independent.

Configure the `voice` section of your existing console YAML. Verified defaults are shown below. Setting `follow_up_seconds` to 0 requires a wake word per request. In verified mode this also restores the two-minute microphone timer. The profile slider sets a fixed similarity threshold. Choose **Auto** to use the duration bands again.

```yaml
voice:
  follow_up_seconds: 180
  minimum_seconds: 0.24
  brief_threshold: 0.22  # under 0.6 s
  short_threshold: 0.27  # 0.6 to under 1.0 s
  medium_threshold: 0.32  # 1.0 to under 1.5 s
  long_threshold: 0.37  # 1.5 s and above
  follow_up_discount: 0.02  # automatic mode only, with a floor of 0.20
```

Check both missed commands and false matches on the profile page before changing thresholds. Set `follow_up_seconds: 0` to require the name on every command.

## Local data

The profile page keeps microphone recordings and transcripts off disk. The file `outputs/live_voice/profile.json` stores speaker embeddings, a model ID and the threshold setting. **Delete profile** removes that file. **Clear** clears the on-screen history. The optional `outputs/live_voice/response.wav` contains only the test reply.

The console listens on the loopback interface and can access the Windows microphone. Keep it private. See [data flow](holostark.md#data-flow) for what the assistant sends to each provider during a conversation.

## Create a test reply

With [Drama 3](drama3.md) running, generate the WAV file for the profile page. Replace `0011` with your reference ID and use text in the language of that reference.

```bash
mkdir -p outputs/live_voice
curl -fsS http://127.0.0.1:8095/v1/audio/speech -H 'Content-Type: application/json' \
  -d '{"model":"drama-3","voice":"0011","input":"I can hear you clearly, sir. Connection established.","seed":3407,"max_tokens":256}' \
  -o outputs/live_voice/response.wav
```

## Tests

After installing the [test dependencies](../README.md#tests), run the microphone and profile tests with fixtures. These tests do not record from your microphone.

```bash
uv run --locked --group dev python -m pytest -q tests/test_live_voice.py tests/test_live_gigaam.py tests/test_voice_profile.py
```
