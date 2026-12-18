# Fish Audio Drama 3 in HoloStark

[Voice Lab](http://127.0.0.1:8095/) generates speech from a reference recording
and its transcript. This zero-shot workflow requires no training. HoloStark runs
[audio.cpp](https://github.com/0xShug0/audio.cpp/blob/7c0253d24a754f77484c2930a1b84e2e1435d3e8/docs/models/fish_drama3.md)
in a separate process and uses the [Drama 3](https://huggingface.co/fishaudio/drama-3)
[GGUF with a Q8 backbone and Q4_K_S experts](https://huggingface.co/Jmica/Drama-3-GGUF).

## First-time setup in WSL 2

Install Git, a C++ compiler, CMake, the CUDA Toolkit, Python with `venv`, and
a version of pip that supports `--python`. The tested configuration uses
CUDA 12.8, Python 3.12 and an RTX 5090 Laptop GPU. Run the commands below
from the repository root.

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
- Without overrides, Voice Lab reads `data/jarvis_ru/corpus_v1/train.jsonl`
  and selects `0011,0012,0015`. For the single recording above, use the
  environment variables in the next section.
- To select a voice in the assistant, set `HOLOSTARK_DRAMA3_VOICE` in the
  console's environment. Otherwise the console uses the first ID in its own
  `DRAMA3_REFERENCES` variable or falls back to `0011`.

### Build and run Voice Lab

The setup script builds the audio.cpp server and CLI, creates
`.models/audio.cpp/venv`, downloads the 22.9 GiB GGUF file and verifies its
SHA-256 checksum. It uses `python3` from `PATH` to create the environment.
Set `DRAMA3_PYTHON` to choose another interpreter. The default CUDA architecture
is `120`. If your GPU needs a different target, set `DRAMA3_CUDA_ARCH` before
building. Free up GPU memory if another large model is running.

```bash
scripts/setup_drama3.sh
DRAMA3_DATASET="$PWD/data/voice" DRAMA3_REFERENCES=0011 scripts/run_drama3.sh
```

Open [Voice Lab](http://127.0.0.1:8095/), select a reference, enter a phrase
and click **Synthesize** or press **Ctrl+Enter**. The interface is in Russian.
The button names here are English translations.
**Compare all** runs the same text and seed against every active reference.
Voice Lab saves jobs, WAV files and ratings in `outputs/fish/drama3/`.
Use `?job={id}` to reopen a comparison.

### systemd user service

After running `scripts/setup_drama3.sh`, stop any manually started instance.
The installer detects the repository root and writes it to the local user
unit. Save any manual changes to an existing unit before replacing it.

```bash
python3 scripts/install_services.py holostark-drama3
systemctl --user daemon-reload
```

For the sample dataset, run `systemctl --user edit holostark-drama3` and
save the following override in the editor.

```ini
[Service]
Environment=DRAMA3_DATASET=data/voice
Environment=DRAMA3_REFERENCES=0011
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

If you do not already have the local Whisper weights, download them and
restart Voice Lab.

```bash
.models/audio.cpp/venv/bin/hf download Systran/faster-whisper-large-v3 \
  --revision edaa852ec7e145841d8ffdb056a99866b5f0a478 \
  --local-dir .models/ASR--faster-whisper-large-v3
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
`DRAMA3_NATIVE_PORT` for audio.cpp. By default, audio.cpp places the experts
from 22 of the 40 layers on the CPU. If you run out of GPU memory, increase
`DRAMA3_CPU_LAYERS` up to 40 and restart the service.
