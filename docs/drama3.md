# Fish Audio Drama 3 in HoloStark

[Voice Lab](http://127.0.0.1:8095/) generates speech from a reference recording
and its transcript. This zero-shot workflow requires no training. HoloStark runs
[audio.cpp](https://github.com/0xShug0/audio.cpp/blob/7c0253d24a754f77484c2930a1b84e2e1435d3e8/docs/models/fish_drama3.md)
in a separate process and uses the [Drama 3](https://huggingface.co/fishaudio/drama-3)
[GGUF with a Q8 backbone and Q4_K_S experts](https://huggingface.co/Jmica/Drama-3-GGUF).

## Native build requirements

Start with the [console setup](../README.md#start-with-the-keyboard). Install Git, a C++ compiler and CMake. Use Visual Studio C++ Build Tools on Windows or Xcode Command Line Tools on macOS. Run all commands from the repository root.

| Host | Automatic backend | Build requirements |
|---|---|---|
| Linux, WSL or Windows with a working NVIDIA driver | CUDA | CUDA Toolkit with `nvcc` on `PATH` or `CUDA_HOME` / `CUDA_PATH` set |
| Apple Silicon | Metal | Apple toolchain with Metal support |
| Other hosts | CPU | Enough system memory for the model and inference buffers |

Use `uv run holostark doctor` to see the detected platform and `uv run holostark setup lab --dry-run` to preview a build. WSL is the tested environment for the full pipeline. Windows and macOS native builds depend on audio.cpp and the available Python wheels. CPU synthesis can be slow.

### Prepare a reference voice

The repository includes no reference recordings. Use a voice you have
permission to synthesize. Save up to 30 seconds of PCM audio as
`data/voice/0011.wav`. Create `data/voice/train.jsonl` with one JSON object
per recording. Replace the sample text with an exact transcript of your audio.

```json
{"audio":"0011.wav","text":"The system is ready.","language":"english","speaker":"my_voice"}
```

- Each reference ID is the numeric filename without the extension. Keep leading
  zeros. Set `DRAMA3_REFERENCES` to a comma-separated list of one to ten unique
  IDs. Voice Lab uses the first ID by default.
- All selected recordings must use the same language, either `english` or
  `russian`. To add pronunciation tests, create `validation.jsonl` with `audio`
  and `text` fields. Keep all WAV files inside the dataset directory.
- A new installation uses `data/voice/train.jsonl` and reference `0011`.
  Existing three-reference installations keep their previous dataset until
  you create `data/voice` or set `DRAMA3_DATASET`.
- To select a voice in the assistant, set `HOLOSTARK_DRAMA3_VOICE` in the
  console's environment. Otherwise the console uses the first ID in its own
  `DRAMA3_REFERENCES` variable or falls back to `0011`.

### Standalone speech server

To serve the reference above directly through audio.cpp without the Voice Lab interface, run these commands from the checkout. The first command builds the native server and downloads the weights.

```sh
uv run holostark setup tts
uv run holostark run tts
```

Leave this terminal open and run `uv run holostark run` in another terminal. The native endpoint defaults to `http://127.0.0.1:18095/v1`. Run only one server on that port. You can instead install the standalone service on Linux or WSL with systemd.

```sh
uv run holostark service tts
systemctl --user daemon-reload
systemctl --user enable --now holostark-tts.service
```

### Start speech with the console

Once you have an audio.cpp server binary, weights and the reference above, create the local file `configs/drama3.local.yaml` under the workspace root. It is ignored by Git.

```yaml
autostart: true
# Optional overrides for an existing GGUF and matching tower adapter
# model: .models/local/drama3.gguf
# adapter: data/voice/adapter
```

Run `uv run holostark run` and open the [console](http://127.0.0.1:8097/). Select **Drama 3** in the speech menu. The console automatically warms the built-in local voice in the background. The first reply can still take longer if warmup is in progress. To disable automatic warmup and cue preloading, set `speech.preload_cues: false` in the console YAML. For manual warmup click **Прогреть голос**. This also works with keyboard input and no microphone. A local server started by the console stops when the console exits.

The default native address is `http://127.0.0.1:18095/v1`. When using Voice Lab as well, start it first so the console can reuse its server. Setting `HOLOSTARK_DRAMA3_BASE_URL` selects an external server and skips autostart. Absent the local file, autostart is off. Check `uv run holostark doctor` for the configured mode, binary and weights.

Paths in this file resolve against the workspace. `DRAMA3_MODEL` overrides `model`. A configured `adapter` directory must contain `adapter.json` and `adapter.safetensors` and applies to every reference on that engine. The optional `codec_batch_frames` (positive integer) and `device_sampling` (boolean) fields override audio.cpp session defaults. Voice Lab reads the same local model and adapter settings.

### Build and run Voice Lab

The installer builds the pinned audio.cpp server and CLI, downloads the 22.9 GiB GGUF file and verifies its SHA-256 checksum. Use `--no-download` if you manage the weights separately and set `DRAMA3_MODEL` to your GGUF path.

```sh
uv run holostark setup lab
```

By default, CUDA builds target the local GPU with CMake's `native` setting. Override this with `DRAMA3_CUDA_ARCH` if needed. Use `--backend cpu`, `--backend cuda` or `--backend metal` to select a build explicitly. The launcher checks the local CMake cache when starting Voice Lab. A runtime override via `DRAMA3_BACKEND` or `run lab --backend` must match a backend supported by the executable.

For the single reference above, start Voice Lab from any supported shell.

```sh
uv run holostark run lab
```

To use another directory or more references, set `DRAMA3_DATASET` and
`DRAMA3_REFERENCES` before launch. For example, in PowerShell you can use

```powershell
$env:DRAMA3_DATASET = "$PWD/data/custom"
$env:DRAMA3_REFERENCES = "0011,0012"
uv run holostark run lab
```

Open [Voice Lab](http://127.0.0.1:8095/), select a reference, enter a phrase
and click **Synthesize** or press **Ctrl+Enter**. The interface is in Russian.
The button names here are English translations.
**Compare all** runs the same text and seed against every active reference.
Voice Lab saves jobs, WAV files and ratings in `outputs/fish/drama3/`.
Use `?job={id}` to reopen a comparison.

Voice Lab accepts four jobs at a time, including the running job. Disconnecting a `/v1/audio/speech` client cancels its pending job and frees that slot. A render already running finishes on the worker. Background jobs submitted through `/api/generate` continue independently. After a restart Voice Lab marks unfinished jobs as `interrupted`.

### systemd user service

On Linux or WSL with systemd, stop any foreground instance after setup.
The installer detects the repository root and writes it to the local user
unit. Save any manual changes to an existing unit before replacing it.

```bash
uv run holostark service lab
systemctl --user daemon-reload
```

For a custom dataset, run `systemctl --user edit holostark-drama3` and
adapt this override to your recordings. The default example needs no override.

```ini
[Service]
Environment=DRAMA3_DATASET=data/custom
Environment=DRAMA3_REFERENCES=0011,0012
```

Start the service, check its health and inspect recent logs.

```bash
systemctl --user start holostark-drama3
curl -fsS http://127.0.0.1:8095/health
journalctl --user -u holostark-drama3 -n 40
```

Run `systemctl --user stop holostark-drama3` to stop both servers. If you move
the checkout, repeat the installation and `daemon-reload` commands, then run
`systemctl --user restart holostark-drama3`. Overrides from `systemctl edit`
survive reinstallation.

### Optional pronunciation checks

Voice Lab uses Whisper on the CPU only for pronunciation checks. Word error
rate (WER) and character error rate (CER) measure how closely the transcript
matches the requested text. Listen to the samples to judge voice similarity.

Install the evaluation extra and download the pinned Whisper weights, then restart Voice Lab. Add `--no-download` if you already have the weights at `.models/ASR--faster-whisper-large-v3` or in `DRAMA3_ASR_PATH`.

```sh
uv run holostark setup evaluation
```

## API

The [Voice Lab API docs](http://127.0.0.1:8095/docs) cover queued jobs
and synchronous synthesis. The first request loads the weights. After about
10 minutes of inactivity, audio.cpp unloads them. Cold starts include model
loading in synthesis time and real-time factor (RTF). Check the `loaded` field
in [`/v1/models`](http://127.0.0.1:18095/v1/models) to see the current state.

### Generate a WAV file

A synchronous request returns a 44.1 kHz WAV file and appears in the Voice Lab
history.

```bash
curl --fail-with-body http://127.0.0.1:8095/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"model":"drama-3","voice":"0011","input":"Good evening, sir. [pause=400] Everything is ready.","seed":3407}' \
  -o jarvis.wav
```

Voice Lab synthesizes the two phrases separately and inserts 400 ms of silence
at `[pause=400]`. It preserves any natural pauses at the phrase boundaries.
Drama 3 interprets tags such as `[sighs]` and `[laughs]` itself.

### Compare references with Whisper

Set `checkpoints` to your active reference IDs. If you followed the single
recording example, use `["0011"]` instead of the three IDs below.

```bash
curl -fsS http://127.0.0.1:8095/api/generate \
  -H 'Content-Type: application/json' \
  -d '{"checkpoints":["0011","0012","0015"],"prompt_ids":["novel-1"],"seed":3407,"analyze":true}'
```

Use the returned `id` in `GET /api/jobs/{id}` or open
`http://127.0.0.1:8095/?job={id}` in your browser.

### Stream directly from audio.cpp

The native endpoint on port 18095 bypasses Voice Lab history, explicit pause
handling and evaluation.

```bash
curl -NfsS http://127.0.0.1:18095/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"model":"drama-3","voice":"0011","input":"Sir, all systems are operational.","response_format":"pcm","stream_format":"sse","seed":3407}'
```

## Runtime settings

Both servers bind to `127.0.0.1`. Set `DRAMA3_PORT` for Voice Lab and
`DRAMA3_NATIVE_PORT` for audio.cpp. The default number of expert layers placed on the CPU is 22 for CUDA, 0 for Metal and 40 for CPU. If you run out of GPU memory, increase `DRAMA3_CPU_LAYERS` up to 40 and restart the service.
