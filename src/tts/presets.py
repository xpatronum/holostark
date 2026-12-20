"""Shared Drama 3 voice presets and runtime settings, independent of the lab UI."""
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import wave

from src.holostark.launcher.native import LocalDrama3, lab_server
from src.holostark.launcher.platform import ROOT, detect_host, system_name
from src.runtime.audiocpp import HOST, AudioCppRuntime

SERVER = lab_server(system_name())


def validate_text(text: str) -> str:
    if not text.strip() or "<|" in text or "<custom_token_" in text:
        raise ValueError("Введите текст без управляющих токенов модели")
    return text.strip()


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
    def environment(cls, local: LocalDrama3 | None = None, *, root: Path = ROOT):
        def path(name, default):
            return Path(os.getenv(name, str(root / default))).expanduser().resolve()

        local = local or LocalDrama3.load(root)
        device = _device()
        layers = {"cpu": "40", "metal": "0", "cuda:0": "22"}
        dataset = path("DRAMA3_DATASET", "data/voice")
        references = "0011"
        # Preserve the original three-reference lab on existing checkouts.
        legacy = root / "data/jarvis_ru/corpus_v1"
        if not os.getenv("DRAMA3_DATASET") and not dataset.exists() and (legacy / "train.jsonl").is_file():
            dataset = legacy
            references = "0011,0012,0015"
        return cls(
            device=device,
            model=local.weights(root),
            local=local,
            dataset=dataset,
            output=path("DRAMA3_OUTPUT", "outputs/fish/drama3"),
            asr_path=path("DRAMA3_ASR_PATH", ".models/ASR--faster-whisper-large-v3"),
            references=tuple(k.strip() for k in os.getenv("DRAMA3_REFERENCES", references).split(",")),
            executable=path("AUDIOCPP_SERVER", SERVER),
            port=int(os.getenv("DRAMA3_NATIVE_PORT", "18095")),
            cpu_layers=int(os.getenv("DRAMA3_CPU_LAYERS", layers[device])),
        )


def read_references(settings):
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
    return {key: refs[key] for key in keys}


def native_config(settings, refs, *, root: Path = ROOT):
    if not 0 <= settings.cpu_layers <= 40 or not 1 <= settings.port <= 65535:
        raise ValueError("Invalid Drama 3 CPU expert layer count or native port")
    backend = settings.device.partition(":")[0]
    presets = {key: {"voice_ref": str(row["path"]), "reference_text": row["metadata"]["reference_text"]}
               for key, row in refs.items()}
    options = {}
    if settings.local.adapter:
        adapter = (root / Path(settings.local.adapter).expanduser()).resolve()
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


def serve():
    settings = Settings.environment()
    config = native_config(settings, read_references(settings))
    AudioCppRuntime(settings.executable, settings.output, config).serve()
