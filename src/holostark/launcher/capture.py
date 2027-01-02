"""Configure WASAPI loopback capture on Windows or across the WSL boundary."""

from importlib import metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

from .platform import PACKAGE_ROOT, PROJECT, ROOT, detect_host


HELPER = PACKAGE_ROOT / "asr/windows_capture.py"


def speex_library() -> Path:
    if path := os.getenv("HOLOSTARK_SPEEX_LIBRARY"):
        return (ROOT / Path(path).expanduser()).resolve()
    name = "libspeexdsp.dll" if detect_host().system == "windows" else "libspeexdsp.so.1"
    return ROOT / "lib" / name


def supported(system: str) -> bool:
    """Check helper availability without executing Windows programs."""
    return system == "windows" or (system == "wsl" and bool(shutil.which("py.exe") and shutil.which("wslpath")))


def windows_command() -> list[str] | None:
    """Return None if the user needs to use browser capture."""
    system = detect_host().system
    if system == "windows":
        return [sys.executable, "-I", "-B", "-u", str(HELPER)]
    if not supported(system):
        return None
    try:
        path = subprocess.check_output(["wslpath", "-w", str(HELPER)], text=True,
                                       timeout=5, stderr=subprocess.DEVNULL).rstrip("\r\n")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if not path:
        return None
    return ["py.exe", "-3", "-I", "-S", "-B", "-u", path]


def _capture_requirements():
    """Read the Windows extra even though the current interpreter runs in WSL."""
    from packaging.requirements import Requirement

    project = PROJECT / "pyproject.toml" if PROJECT is not None else None
    if project is not None and project.is_file():
        with project.open("rb") as file:
            entries = tomllib.load(file)["project"]["optional-dependencies"]["capture"]
        return [Requirement(entry) for entry in entries]

    windows = {"sys_platform": "win32", "extra": ""}
    with_capture = {**windows, "extra": "capture"}
    packages = []
    for entry in metadata.requires("holostark") or []:
        req = Requirement(entry)
        if req.marker and req.marker.evaluate(with_capture) and not req.marker.evaluate(windows):
            req.marker = None
            packages.append(req)
    return packages


def _install_wsl(command: list[str]) -> None:
    from packaging.utils import canonicalize_name

    info = json.loads(subprocess.check_output([*command, "--inventory"], timeout=15))
    installed = {canonicalize_name(name): version for name, version in info["installed"].items()}
    dependencies = _capture_requirements()
    if not dependencies:
        raise RuntimeError("The holostark distribution is missing its capture extra.")
    if all(canonicalize_name(req.name) in installed and
           installed[canonicalize_name(req.name)] in req.specifier for req in dependencies):
        return
    subprocess.run(["py.exe", "-3", "-I", "-m", "pip", "install", "--disable-pip-version-check",
                    "--only-binary=:all:", "--target", info["target"], "--upgrade",
                    *map(str, dependencies)], check=True)


def setup_capture() -> None:
    """Install isolated Windows packages from WSL and list devices without recording."""
    command = windows_command()
    if not command:
        if detect_host().system == "wsl":
            raise RuntimeError("WSL capture needs py.exe, wslpath and Windows interop. Browser input is available.")
        raise RuntimeError("WASAPI capture requires Windows or WSL. Use browser input on this platform.")
    if detect_host().system == "wsl":
        _install_wsl(command)
    subprocess.run([*command, "--list"], check=True, timeout=15)
    library = speex_library()
    if not library.is_file():
        print(f"To enable echo cancellation and WASAPI, place SpeexDSP at {library}. Using browser input until then.")
