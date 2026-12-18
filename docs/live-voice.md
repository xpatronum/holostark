# Microphone setup and speaker verification

Use the [voice profile page](http://127.0.0.1:8097/profile) to enroll your voice and test recognition against background audio. Use the [voice console](http://127.0.0.1:8097/) for a conversation. The profile page can play a fixed test reply when it recognizes you.

The interface and enrollment prompts are currently in Russian. During enrollment, read the Russian sentence on screen as written. The server checks the transcript against that sentence. This guide uses English names for the controls.

## Choose a capture mode

- **Windows** captures the microphone and the PC's playback audio through WASAPI. Choose this mode in WSL when a movie is playing through the same PC. The playback channel gives the echo canceller a reference signal. It cannot capture playback from a separate TV.
- **Browser** uses the browser's default microphone and built-in echo cancellation. This mode works without a separate Windows playback channel or the Windows capture helper.

## Install the microphone dependencies

Start with the [console setup](../README.md#start-with-the-keyboard). In the same Python environment, install compatible CPU builds of `torch` and `torchaudio`, plus `onnxruntime`. Use `VOICE_PYTHON` to select that interpreter when starting the console.

Streaming recognition requires a local [audio.cpp](https://github.com/0xShug0/audio.cpp) source tree with GigaAM v4 support. From the repository root, build the CPU library separately from the Drama 3 server.

```bash
scripts/setup_live_gigaam.sh
```

The first build uses `.models/audio.cpp/src` from the [Drama 3 installer](drama3.md). To use another checkout, set `AUDIOCPP_SRC` to its source directory. Subsequent builds reuse the source directory in the CMake cache unless you override it.

Place the following files at the listed paths relative to the repository root.

| Source | Destination |
|---|---|
| [GigaAM v4 GGUF](https://huggingface.co/amx-community/GigaAM-v4-GGUF) | `.models/speaker-probe/gigaam-v4-rnnt-q8_0.gguf` |
| `voxceleb_resnet34_LM.onnx` from [WeSpeaker ResNet34-LM](https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/tree/f0c48c298fd835726c27956a5d617bad7115627e) | `.models/Wespeaker--resnet34/model.onnx` |
| `silero_vad_v6.onnx` from faster-whisper 1.2.1 | `.models/speaker-probe/silero_vad_v6.onnx` |
| `libspeexdsp.so.1` from `libspeexdsp1`, needed only for Windows capture | `.models/speaker-probe/libspeexdsp.so.1` |

For Windows capture, run `scripts/setup_voice_capture.sh` from WSL. The script uses `py.exe` to install PyAudioWPatch, NumPy and soxr in your Windows local application data directory. It lists the available devices without recording audio.

## Start the console in WSL

If the keyboard-only server is still running, stop it first. Start a new session from the repository root with `HOLOSTARK_MIC` unset. The example uses the virtual environment from the console setup.

```bash
tmux new-session -d -s jarvis-live 'exec env -u HOLOSTARK_MIC VOICE_PYTHON="$PWD/.venv/bin/python" bash scripts/run_holostark.sh'
```

Once the server is ready, check its status.

```bash
curl -fsS http://127.0.0.1:8097/api/status
```

If `profile` is `null`, check the WeSpeaker model path and the Python dependencies. Use `tmux capture-pane -pt jarvis-live` to inspect the log and `tmux send-keys -t jarvis-live C-c` to stop the server.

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

In Windows mode, a helper process pipes microphone and playback audio into WSL as 16 kHz PCM16. SpeexDSP cancels echo. Silero voice activity detection (VAD) marks utterance boundaries. GigaAM v4 RNN-T Q8_0 runs on the CPU through audio.cpp. Its 320 ms of lookahead is only part of the latency. The system also waits for the end of the utterance and verifies the speaker.

WeSpeaker compares the complete utterance and shorter windows against your averaged voice profile. The automatic threshold is an initial estimate based on how similar your enrollment samples are. Short, quiet or inconsistent utterances may fail verification. A provisional match during speech cannot trigger a reply. Recordings and cloned voices can fool the check. Never rely on it to authorize sensitive actions.

Developers can replace the recognizer or speaker profile through [`IRecognitionProvider` and `ISpeakerProfile`](../src/asr/mask.py). The recognizer accepts mono 16 kHz float32 samples. `push` returns the cumulative transcript and `finish` returns the final text. The server calls `verify` on the whole utterance before passing a voice request to the assistant. See the [provider guide](holostark.md#provider-interfaces).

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
.venv/bin/python -m pytest -q tests/test_live_voice.py tests/test_live_gigaam.py tests/test_voice_profile.py
```
