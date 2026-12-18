"""Host capabilities shared by the CLI and the native audio providers."""
from dataclasses import dataclass
from functools import cached_property
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys


PROJECT = Path(__file__).resolve().parents[3]


def _workspace() -> Path:
    if override := os.environ.get("HOLOSTARK_HOME"):
        return Path(override).expanduser().resolve()
    if (PROJECT / "pyproject.toml").is_file():
        return PROJECT
    # Wheels may live in read-only site-packages. Keep user data outside them.
    base = os.environ.get("LOCALAPPDATA" if sys.platform == "win32" else "XDG_DATA_HOME")
    return (Path(base) if base else Path.home() / ".local/share") / "holostark"


ROOT = _workspace()


def system_name() -> str:
    if sys.platform == "linux":
        if os.getenv("WSL_INTEROP") or "microsoft" in platform.release().lower():
            return "wsl"
        return "linux"
    return {"darwin": "macos", "win32": "windows"}.get(sys.platform, sys.platform)


@dataclass(frozen=True)
class Host:
    system: str
    machine: str

    @property
    def systemd(self) -> bool:
        return self.system in {"linux", "wsl"} and bool(shutil.which("systemctl")) and Path("/run/systemd/system").is_dir()

    @cached_property
    def cuda_root(self) -> Path | None:
        for variable in ("CUDA_HOME", "CUDA_PATH"):
            if directory := os.getenv(variable):
                return Path(directory).expanduser()
        if compiler := shutil.which("nvcc"):
            return Path(compiler).resolve().parents[1]
        if self.system in {"linux", "wsl"} and Path("/usr/local/cuda/bin/nvcc").is_file():
            return Path("/usr/local/cuda")
        return None

    @cached_property
    def backend(self) -> str:
        if self.system == "macos" and self.machine in {"arm64", "aarch64"}:
            return "metal"
        if self.system in {"linux", "wsl", "windows"}:
            smi = shutil.which("nvidia-smi")
            if not smi and self.system == "wsl" and Path("/usr/lib/wsl/lib/nvidia-smi").is_file():
                smi = "/usr/lib/wsl/lib/nvidia-smi"
            if smi:
                try:
                    query = subprocess.run([smi, "--query-gpu=name", "--format=csv,noheader"],
                                           capture_output=True, timeout=4)
                    if query.returncode == 0 and query.stdout.strip():
                        return "cuda"
                except (OSError, subprocess.TimeoutExpired):
                    pass
        return "cpu"


def detect_host() -> Host:
    return Host(system_name(), platform.machine().lower())
