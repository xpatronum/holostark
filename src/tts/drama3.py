"""Fish Audio Drama 3 Voice Lab backed by one local audio.cpp server."""
import asyncio
import base64
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from http.client import HTTPConnection
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
from threading import Thread
import time
import wave

from fastapi import HTTPException

from src.holostark.launcher.native import LocalDrama3, lab_server
from src.holostark.launcher.platform import detect_host, system_name
from src.tts.evaluation import error_rates
from src.tts.mask import IVoiceEngine
from src.tts.pauses import parse_pauses, render_pauses
from src.tts.voice_lab import PROJECT_ROOT, create_lab, evaluation_prompts, validate_text

SERVER = lab_server(system_name())
HOST = "127.0.0.1"


def _relay_cuda_logs(stderr):
    """Keep native diagnostics while suppressing per-token GGML graph messages."""
    with stderr:
        for line in stderr:
            if line.startswith(b"CUDA Graph id ") and line.rstrip().endswith(b" reused"):
                continue
            if not line.startswith(b"ggml_backend_cuda_graph_compute: CUDA graph warmup complete"):
                sys.stderr.write(line.decode("utf-8", errors="replace"))


def _device() -> str:
    backend = os.getenv("DRAMA3_BACKEND") or detect_host().backend
    if backend not in ("cpu", "metal", "cuda"):
        raise ValueError("DRAMA3_BACKEND must be cpu, metal or cuda")
    return "cuda:0" if backend == "cuda" else backend


@dataclass
class Settings:
    model: Path
    dataset: Path
    output: Path
    asr_path: Path
    references: tuple[str, ...] = ("0011",)
    device: str = field(default_factory=_device)
    asr_device: str = "cpu"
    asr_model: str = "Systran/faster-whisper-large-v3"
    asr_revision: str = "edaa852ec7e145841d8ffdb056a99866b5f0a478"
    executable: Path = SERVER
    port: int = 18095
    cpu_layers: int = 22
    local: LocalDrama3 = field(default_factory=LocalDrama3)

    model_id = "drama-3"
    sample_rate = 44100
    inline_tags = True
    checkpoint_header = "X-Drama3-Reference"

    @classmethod
    def environment(cls, local: LocalDrama3 | None = None):
        def path(name, default):
            return Path(os.getenv(name, str(PROJECT_ROOT / default))).expanduser().resolve()

        local = local or LocalDrama3.load(PROJECT_ROOT)
        device = _device()
        layers = {"cpu": "40", "metal": "0", "cuda:0": "22"}
        dataset = path("DRAMA3_DATASET", "data/voice")
        references = "0011"
        # Preserve the original three-reference lab on existing checkouts.
        legacy = PROJECT_ROOT / "data/jarvis_ru/corpus_v1"
        if not os.getenv("DRAMA3_DATASET") and not dataset.exists() and (legacy / "train.jsonl").is_file():
            dataset = legacy
            references = "0011,0012,0015"
        return cls(
            device=device,
            model=local.weights(PROJECT_ROOT),
            local=local,
            dataset=dataset,
            output=path("DRAMA3_OUTPUT", "outputs/fish/drama3"),
            asr_path=path("DRAMA3_ASR_PATH", ".models/ASR--faster-whisper-large-v3"),
            references=tuple(k.strip() for k in os.getenv("DRAMA3_REFERENCES", references).split(",")),
            executable=path("AUDIOCPP_SERVER", SERVER),
            port=int(os.getenv("DRAMA3_NATIVE_PORT", "18095")),
            cpu_layers=int(os.getenv("DRAMA3_CPU_LAYERS", layers[device])),
        )

    @staticmethod
    def resolve_speech(request, voice, default):
        if request.model not in {None, "drama-3", "fishaudio/drama-3", "fish_drama3"}:
            raise HTTPException(422, "Expected model drama-3")
        return default if request.voice in {None, voice} else request.voice


def discover(settings):
    """Expose only the configured reference IDs from the local manifest."""
    keys = settings.references
    if not 1 <= len(keys) <= 10 or len(set(keys)) != len(keys) or any(
        not key.isascii() or not key.isdigit() for key in keys
    ):
        raise ValueError("Select 1–10 distinct numeric reference IDs")

    refs = {}
    dataset = settings.dataset.resolve()
    manifest = dataset / "train.jsonl"
    if not manifest.is_file():
        raise FileNotFoundError("Set DRAMA3_DATASET to the directory containing train.jsonl (docs/drama3.md)")
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        path = Path(row["audio"])
        key = path.stem
        if key not in keys:
            continue
        audio = (dataset / path).resolve()
        if (key in refs or not audio.is_relative_to(dataset)
                or audio.suffix.lower() != ".wav" or not audio.is_file()):
            raise ValueError(f"Invalid or duplicate Drama 3 reference {key}")
        with wave.open(str(audio), "rb") as wav:
            seconds = wav.getnframes() / wav.getframerate()
        if not 0 < seconds <= 30:
            raise ValueError(f"Expected a reference of at most 30 seconds for {key}")
        language = row.get("language", "russian")
        if language not in {"russian", "english"}:
            raise ValueError(f"Unsupported evaluation language for {key}")
        refs[key] = {"id": key, "path": audio, "metadata": {
            "backend": "fish_drama3", "model_size": "35B MoE", "runtime": "audio.cpp",
            "speaker": row.get("speaker", key), "language": language,
            "supports_instruct": False, "supports_stress_marks": False,
            "reference_url": f"/api/references/{key}", "reference_text": validate_text(row["text"]),
            "reference_seconds": seconds,
        }}
    missing = set(keys) - refs.keys()
    if missing:
        raise ValueError(f"Missing Drama 3 references in train.jsonl: {sorted(missing)}")
    if len({row["metadata"]["language"] for row in refs.values()}) != 1:
        raise ValueError("Choose references in one language for comparison")
    return {key: refs[key] for key in keys}, keys[0], evaluation_prompts(dataset, refs[keys[0]]["metadata"]["language"])


def native_config(settings, refs):
    if not 0 <= settings.cpu_layers <= 40 or not 1 <= settings.port <= 65535:
        raise ValueError("Invalid Drama 3 CPU expert layer count or native port")
    backend = settings.device.partition(":")[0]
    presets = {key: {"voice_ref": str(row["path"]), "reference_text": row["metadata"]["reference_text"]}
               for key, row in refs.items()}
    options = {}
    if settings.local.adapter:
        adapter = (PROJECT_ROOT / Path(settings.local.adapter).expanduser()).resolve()
        if not all((adapter / name).is_file() for name in ("adapter.json", "adapter.safetensors")):
            raise FileNotFoundError("Check the configured Drama 3 adapter directory")
        options["fish_drama3.lora"] = str(adapter)
    if settings.local.codec_batch_frames is not None:
        options["fish_drama3.codec_batch_frames"] = settings.local.codec_batch_frames
    if settings.local.device_sampling is not None:
        options["fish_drama3.device_sampling"] = settings.local.device_sampling
    return {
        "host": HOST, "port": settings.port, "backend": backend, "device": 0, "threads": 8,
        "max_loaded_models": 1, "lazy_load": True, "idle_unload_ms": 600000,
        "log_request_body": False, "ui": False,
        "models": [{
            "id": settings.model_id, "family": "fish_drama3", "path": str(settings.model),
            "task": "tts", "mode": "streaming", "voice_presets": presets,
            "default_voice_preset": settings.references[0],
            "session_options": {
                **options,
                "moe_cpu_expert_layers": settings.cpu_layers,
                "moe_cpu_expert_mmap": True,
                "fish_drama3.context_length": 2048,
                "fish_drama3.perf_mode": "cuda_perf" if backend == "cuda" else "off",
                "fish_drama3.codec_encoder_chunk_samples": 65536,
                "fish_drama3.reference_cache_dir": str(settings.output / "cache"),
            },
        }],
    }


class DramaEngine(IVoiceEngine):
    def __init__(self, settings, checkpoints):
        self.settings = settings
        self.checkpoints = checkpoints
        self.loaded = None
        self.asr = None
        self.process = None

    def close(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            self.process = None
        self.loaded = None

    def _api(self, endpoint, payload=None, timeout=600):
        client = HTTPConnection(HOST, self.settings.port, timeout=timeout)
        try:
            body = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
            client.request("POST" if body else "GET", endpoint, body, {"Content-Type": "application/json"})
            response = client.getresponse()
            if response.status != 200:
                reason = response.read(1024).decode(errors="replace")
                raise RuntimeError(f"audio.cpp HTTP {response.status}: {reason}")
            return json.loads(response.read())
        finally:
            client.close()

    def load(self, checkpoint):
        t = time.perf_counter()
        if self.process is None or self.process.poll() is not None:
            settings = self.settings
            if not settings.model.is_file() or not settings.executable.is_file():
                raise FileNotFoundError("Run holostark setup lab to build audio.cpp and download Drama 3")
            config = native_config(settings, self.checkpoints)
            with socket.socket() as check:
                check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                check.bind((HOST, settings.port))
            config_path = settings.output / "audio.cpp.json"
            config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
            self.process = subprocess.Popen(
                [str(settings.executable), "--config", str(config_path), "--no-ui"], cwd=settings.output,
                stderr=subprocess.PIPE if settings.device.startswith("cuda") else None)
            if self.process.stderr is not None:
                Thread(target=_relay_cuda_logs, args=(self.process.stderr,), daemon=True).start()
            try:
                while self.process.poll() is None:
                    if time.perf_counter() - t > 120:
                        raise TimeoutError("audio.cpp startup timed out")
                    try:
                        self._api("/health", timeout=2)
                        break
                    except OSError:
                        time.sleep(0.25)
                else:
                    raise RuntimeError(f"audio.cpp exited with code {self.process.returncode}")
            except BaseException:
                self.close()
                raise
        self.loaded = checkpoint
        return time.perf_counter() - t

    def synthesize(self, checkpoint, fragment, request):
        import soundfile as sf

        entry = self.checkpoints[checkpoint]
        # The task endpoint exposes reached_limit, which the plain WAV endpoint drops.
        result = self._api("/v1/tasks/run", {
            "model": self.settings.model_id,
            "request": {
                "text": fragment, "voice_ref": str(entry["path"]),
                "seed": request.seed, "max_tokens": request.max_tokens,
                "options": {"reference_text": entry["metadata"]["reference_text"],
                            "temperature": request.temperature, "top_p": 0.9, "top_k": 4097},
            },
        })
        if result.get("custom_schema_output", {}).get("data", {}).get("reached_limit"):
            raise ValueError("Drama 3 достигла лимита генерации. Увеличьте лимит или сократите текст.")
        if not result.get("audio"):
            raise ValueError("audio.cpp returned no speech")
        pcm, rate = sf.read(BytesIO(base64.b64decode(result["audio"], validate=True)), dtype="float32")
        if rate != self.settings.sample_rate:
            raise ValueError(f"Unexpected Drama 3 sample rate: {rate}")
        return pcm, rate

    def generate(self, checkpoint, text, output, request):
        import numpy as np
        import soundfile as sf

        load_seconds = self.load(checkpoint)
        started = time.perf_counter()

        def synthesize(fragment):
            return self.synthesize(checkpoint, fragment, request)

        wave, rate, pauses = render_pauses(text, synthesize, inline_tags=self.settings.inline_tags)
        synthesis_seconds = time.perf_counter() - started
        sf.write(output, wave, rate, subtype="PCM_16")
        result = {"sample_rate": rate, "audio_seconds": len(wave) / rate,
            "inserted_pauses": pauses,
            "inserted_pause_seconds": sum(p['duration_ms'] for p in pauses) / 1000,
            "speech_segments": sum(isinstance(p, str) for p in parse_pauses(text, inline_tags=self.settings.inline_tags).parts),
            "synthesis_seconds": synthesis_seconds, "model_load_seconds": load_seconds,
            "rtf": synthesis_seconds / (len(wave) / rate), "peak": float(np.max(np.abs(wave))),
            "clipped_fraction": float(np.mean(np.abs(wave) >= 1)),
            "rms_dbfs": float(20 * np.log10(max(float(np.sqrt(np.mean(wave**2))), 1e-10)))}
        return result

    def analyze(self, audio, text):
        import soundfile as sf
        from scipy.signal import resample_poly
        from faster_whisper import WhisperModel

        started = time.perf_counter()
        if self.asr is None:
            if not (self.settings.asr_path / "model.bin").is_file():
                raise ValueError("Local Whisper weights are missing")
            device = self.settings.asr_device or ("cuda" if self.settings.device.startswith("cuda") else "cpu")
            if device not in {"cpu", "cuda"}:
                raise ValueError("ASR device must be cpu or cuda")
            self.asr = WhisperModel(str(self.settings.asr_path), device=device,
                compute_type="float16" if device == "cuda" else "int8", cpu_threads=4)
        wave, rate = sf.read(audio, dtype="float32")
        if rate != self.settings.sample_rate:
            raise ValueError("Unexpected audio sample rate")
        wave = resample_poly(wave, 16000, rate).astype("float32")
        language = self.checkpoints[self.loaded]['metadata'].get('language', 'english')
        asr_language = {'english': 'en', 'russian': 'ru'}.get(language)
        segments, _ = self.asr.transcribe(wave, language=asr_language, beam_size=5, temperature=0,
                                         condition_on_previous_text=False, vad_filter=False)
        segments = list(segments)
        transcript = " ".join(s.text.strip() for s in segments)
        return {"asr_text": transcript, "asr_seconds": time.perf_counter() - started,
                "quality": error_rates(text, transcript, language), "asr_model": self.settings.asr_model,
                "asr_revision": self.settings.asr_revision,
                "asr_low_confidence": not segments or any(s.avg_logprob < -0.8 or s.no_speech_prob > 0.4 for s in segments)}

    @classmethod
    async def _start_local(cls) -> IVoiceEngine | None:
        local = LocalDrama3.load(PROJECT_ROOT)
        if not local.autostart:
            return None
        settings = Settings.environment(local)
        try:
            _, writer = await asyncio.open_connection(HOST, settings.port)
        except ConnectionRefusedError:
            pass
        else:
            writer.close()
            await writer.wait_closed()
            return None

        refs, default, _ = discover(settings)
        settings.output.mkdir(mode=0o700, parents=True, exist_ok=True)
        engine = cls(settings, refs)
        loading = asyncio.create_task(asyncio.to_thread(engine.load, default))
        try:
            await asyncio.shield(loading)
        except BaseException:
            # Wait for the loader thread before cleanup, even on startup cancellation.
            await asyncio.gather(loading, return_exceptions=True)
            await asyncio.to_thread(engine.close)
            raise
        return engine

    @classmethod
    @asynccontextmanager
    async def console_runtime(cls):
        """The console can share a running server or own one local engine."""
        engine = None
        if not os.getenv("HOLOSTARK_DRAMA3_BASE_URL"):
            try:
                engine = await cls._start_local()
            except (OSError, ValueError, RuntimeError) as exc:
                logging.getLogger("uvicorn.error").warning(
                    "Local Drama 3 startup failed (%s). Check holostark doctor and configs/drama3.local.yaml.",
                    type(exc).__name__,
                )
        try:
            yield
        finally:
            if engine is not None:
                await asyncio.to_thread(engine.close)


def create_app(settings=None, engine_factory=DramaEngine):
    return create_lab(lambda: settings or Settings.environment(), engine_factory, discover,
                      "HoloStark · Fish Audio Drama 3 · audio.cpp")


app = create_app()
