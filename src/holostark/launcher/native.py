"""Build the pinned audio.cpp runtime and the independent CPU recognition library."""

import hashlib
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from pydantic import BaseModel, ConfigDict, Field, ValidationError
import yaml

from .platform import ROOT, system_name

AUDIOCPP_COMMIT = "7c0253d24a754f77484c2930a1b84e2e1435d3e8"
MODEL_REPO = "Jmica/Drama-3-GGUF"
MODEL_REVISION = "060acc8e5d9e5d16baf647c775dfe1a1438f5f35"
GGUF = "drama-3-backbone-8bit-experts-Q4_K_S.gguf"
GGUF_SHA256 = "4ffc1028e0133497a551c5661a6b709639c4ac0da38b8d421ee51f52ab4b0574"
LAB_BUILD = ROOT / ".models/audio.cpp/build"
MIC_MODELS = "gigaam_asr,open_wake_word"
MIC_BUILD = ROOT / ".models/speaker-probe/live"
MODEL_PATH = ROOT / ".models" / MODEL_REPO.replace("/", "--") / GGUF


class LocalDrama3(BaseModel):
    """Optional machine-local assets shared by the console and Voice Lab."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True,
                              str_min_length=1, hide_input_in_errors=True)
    autostart: bool = False
    model: str | None = None
    adapter: str | None = None
    codec_batch_frames: int | None = Field(default=None, ge=1)
    device_sampling: bool | None = None

    @staticmethod
    def config_path(root: Path) -> Path:
        return root / "configs/drama3.local.yaml"

    @classmethod
    def load(cls, root: Path):
        path = cls.config_path(root)
        if not path.is_file():
            return cls()
        try:
            return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        except (yaml.YAMLError, UnicodeError, ValidationError):
            raise ValueError("Check configs/drama3.local.yaml") from None

    def weights(self, root: Path) -> Path:
        path = os.getenv("DRAMA3_MODEL") or self.model
        return (root / Path(path).expanduser()).resolve() if path else MODEL_PATH


def mic_library(system: str) -> Path:
    names = {"windows": "audiocpp.dll", "macos": "libaudiocpp.dylib"}
    return MIC_BUILD / "bin" / names.get(system, "libaudiocpp.so")


def mic_ready(system: str, *, wake: bool) -> bool:
    """Upgrade managed GigaAM-only builds once. Leave prebuilt libraries usable."""
    library = mic_library(system)
    if not library.is_file():
        return False
    cache = MIC_BUILD / "CMakeCache.txt"
    if wake and cache.is_file():
        for line in cache.read_text(encoding="utf-8").splitlines():
            if line.startswith("AUDIOCPP_MODELS:"):
                return "open_wake_word" in line.partition("=")[2].split(",")
    return True


def lab_server(system: str) -> Path:
    return LAB_BUILD / "bin" / ("audiocpp_server.exe" if system == "windows" else "audiocpp_server")


def built_backend(system: str) -> str | None:
    """Keep an explicit CPU build usable on hosts with a GPU."""
    cache = LAB_BUILD / "CMakeCache.txt"
    if os.getenv("AUDIOCPP_SERVER") or not cache.is_file() or not lab_server(system).is_file():
        return None
    flags = cache.read_text(encoding="utf-8").splitlines()
    for backend in ("cuda", "metal"):
        if f"ENGINE_ENABLE_{backend.upper()}:BOOL=ON" in flags:
            return backend
    return "cpu"


def _pinned_source() -> Path:
    source = LAB_BUILD.parent / "src"
    if not source.exists():
        source.parent.mkdir(parents=True, exist_ok=True)
        # A failed fetch must not strand an empty checkout at the managed path.
        with TemporaryDirectory(dir=source.parent) as tmp:
            checkout = Path(tmp) / "src"
            subprocess.run(["git", "clone", "--no-checkout", "--depth", "1",
                            "https://github.com/0xShug0/audio.cpp.git", checkout], check=True)
            subprocess.run(["git", "-C", checkout, "fetch", "--depth", "1", "origin", AUDIOCPP_COMMIT], check=True)
            subprocess.run(["git", "-C", checkout, "checkout", "--detach", AUDIOCPP_COMMIT], check=True)
            checkout.rename(source)
    if not (source / ".git").exists() or subprocess.check_output(
        ["git", "-C", source, "rev-parse", "HEAD"], text=True
    ).strip() != AUDIOCPP_COMMIT:
        raise RuntimeError(f"Expected audio.cpp {AUDIOCPP_COMMIT} at {source}. Existing checkout left unchanged.")
    subprocess.run(["git", "-C", source, "submodule", "update", "--init", "--recursive", "--depth", "1"],
                   check=True)
    return source


def _build(source: Path, dest: Path, model: str, backend: str, targets: list[str], jobs: str) -> None:
    flags = [
        "-DCMAKE_BUILD_TYPE=Release",
        # Multi-configuration generators otherwise put DLLs in bin/Release.
        f"-DCMAKE_RUNTIME_OUTPUT_DIRECTORY_RELEASE={dest / 'bin'}",
        f"-DCMAKE_LIBRARY_OUTPUT_DIRECTORY_RELEASE={dest / 'bin'}",
        "-DAUDIOCPP_BUILD_C_API=ON", "-DAUDIOCPP_BUILD_NATIVE_MODEL_MANAGER=OFF",
        "-DAUDIOCPP_MODEL_SET=custom", f"-DAUDIOCPP_MODELS={model}",
        "-DENGINE_ENABLE_VULKAN=OFF",
        f"-DENGINE_ENABLE_METAL={'ON' if backend == 'metal' else 'OFF'}",
        f"-DENGINE_ENABLE_CUDA={'ON' if backend == 'cuda' else 'OFF'}",
    ]
    if " " in str(source) and os.name != "nt":
        include = Path(__file__).with_name("sentencepiece.cmake")
        flags.append(f"-DCMAKE_PROJECT_sentencepiece_INCLUDE={include}")
    if model == MIC_MODELS:
        flags.extend(["-DENGINE_ENABLE_NATIVE_CPU=ON", "-DENGINE_ENABLE_CPU_ALL_VARIANTS=OFF"])
        if system_name() == "macos":
            # Apple Clang has no bundled OpenMP. Avoid loading a second libomp beside torch.
            flags.extend(["-DENGINE_ENABLE_OPENMP=OFF", "-DGGML_OPENMP=OFF"])
    else:
        flags.append("-DAUDIOCPP_DEPLOYMENT_BUILD=ON")
    if backend == "cuda":
        arch = os.getenv("DRAMA3_CUDA_ARCH") or "native"
        flags.extend([f"-DCMAKE_CUDA_ARCHITECTURES={arch}", "-DGGML_CUDA_FA_ALL_QUANTS=OFF"])
    subprocess.run(["cmake", "-S", source, "-B", dest, *flags], check=True)
    subprocess.run(["cmake", "--build", dest, "--config", "Release", "--parallel", jobs, "--target", *targets],
                   check=True)


def setup_mic() -> None:
    """Use a custom source tree when requested, otherwise reuse the previous CMake source."""
    source = os.getenv("AUDIOCPP_SRC")
    cache = MIC_BUILD / "CMakeCache.txt"
    if not source and cache.is_file():
        for line in cache.read_text(encoding="utf-8").splitlines():
            if line.startswith("CMAKE_HOME_DIRECTORY:INTERNAL="):
                cached = Path(line.partition("=")[2])
                if (cached / "CMakeLists.txt").is_file() and cached.resolve() != (LAB_BUILD.parent / "src").resolve():
                    source = str(cached)
                break
    tree = Path(source).expanduser().resolve() if source else _pinned_source()
    if not (tree / "CMakeLists.txt").is_file():
        raise FileNotFoundError(f"Missing audio.cpp CMakeLists.txt at {tree}. Check AUDIOCPP_SRC.")
    _build(tree, MIC_BUILD, MIC_MODELS, "cpu", ["audiocpp"], "5")


def _weights() -> None:
    if not MODEL_PATH.is_file():
        os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
        os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "90")
        from huggingface_hub import hf_hub_download

        hf_hub_download(repo_id=MODEL_REPO, filename=GGUF, revision=MODEL_REVISION, local_dir=MODEL_PATH.parent)
    with MODEL_PATH.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != GGUF_SHA256:
            raise RuntimeError(f"SHA-256 mismatch for {MODEL_PATH}. Move the file aside and rerun holostark setup lab.")


def setup_lab(backend: str, *, download: bool = True) -> None:
    if backend not in ("cpu", "metal", "cuda"):
        raise ValueError(f"Unsupported Drama 3 backend {backend!r}")
    _build(_pinned_source(), LAB_BUILD, "fish_drama3", backend,
           ["audiocpp_cli", "audiocpp_server"], os.getenv("DRAMA3_BUILD_JOBS") or "8")
    if download:
        _weights()
