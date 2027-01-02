"""Build the CPU microphone library."""

import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from .platform import ROOT, system_name

AUDIOCPP_COMMIT = "7c0253d24a754f77484c2930a1b84e2e1435d3e8"
MIC_SOURCE = ROOT / ".models/audio.cpp/src"
MIC_MODELS = "gigaam_asr,open_wake_word"
MIC_BUILD = ROOT / ".models/speaker-probe/live"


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


def _pinned_source() -> Path:
    source = MIC_SOURCE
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


def _build(source: Path) -> None:
    flags = [
        "-DCMAKE_BUILD_TYPE=Release",
        # Multi-configuration generators otherwise put DLLs in bin/Release.
        f"-DCMAKE_RUNTIME_OUTPUT_DIRECTORY_RELEASE={MIC_BUILD / 'bin'}",
        f"-DCMAKE_LIBRARY_OUTPUT_DIRECTORY_RELEASE={MIC_BUILD / 'bin'}",
        "-DAUDIOCPP_BUILD_C_API=ON", "-DAUDIOCPP_BUILD_NATIVE_MODEL_MANAGER=OFF",
        "-DAUDIOCPP_MODEL_SET=custom", f"-DAUDIOCPP_MODELS={MIC_MODELS}",
        "-DENGINE_ENABLE_VULKAN=OFF", "-DENGINE_ENABLE_METAL=OFF", "-DENGINE_ENABLE_CUDA=OFF",
        "-DENGINE_ENABLE_NATIVE_CPU=ON", "-DENGINE_ENABLE_CPU_ALL_VARIANTS=OFF",
    ]
    if " " in str(source) and os.name != "nt":
        include = Path(__file__).with_name("sentencepiece.cmake")
        flags.append(f"-DCMAKE_PROJECT_sentencepiece_INCLUDE={include}")
    if system_name() == "macos":
        # Apple Clang has no bundled OpenMP. Avoid loading a second libomp beside torch.
        flags.extend(["-DENGINE_ENABLE_OPENMP=OFF", "-DGGML_OPENMP=OFF"])
    subprocess.run(["cmake", "-S", source, "-B", MIC_BUILD, *flags], check=True)
    subprocess.run(["cmake", "--build", MIC_BUILD, "--config", "Release", "--parallel", "5",
                    "--target", "audiocpp"], check=True)


def setup_mic() -> None:
    """Use a custom source tree when requested, otherwise reuse the previous CMake source."""
    source = os.getenv("AUDIOCPP_SRC")
    cache = MIC_BUILD / "CMakeCache.txt"
    if not source and cache.is_file():
        for line in cache.read_text(encoding="utf-8").splitlines():
            if line.startswith("CMAKE_HOME_DIRECTORY:INTERNAL="):
                cached = Path(line.partition("=")[2])
                if (cached / "CMakeLists.txt").is_file() and cached.resolve() != MIC_SOURCE.resolve():
                    source = str(cached)
                break
    tree = Path(source).expanduser().resolve() if source else _pinned_source()
    if not (tree / "CMakeLists.txt").is_file():
        raise FileNotFoundError(f"Missing audio.cpp CMakeLists.txt at {tree}. Check AUDIOCPP_SRC.")
    _build(tree)
