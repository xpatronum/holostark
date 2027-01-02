"""Workspace location and platform detection for the CLI and audio capture."""
from dataclasses import dataclass
import os
from pathlib import Path
import platform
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


def detect_host() -> Host:
    return Host(system_name(), platform.machine().lower())
