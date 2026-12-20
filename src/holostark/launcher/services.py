"""Install user services from the current environment."""
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from .platform import PROJECT, ROOT

TEMPLATES = {
    "tts": "configs/tts/holostark-tts.service.in",
    "lab": "configs/tts/holostark-drama3.service.in",
}


def _install(path: Path, data: bytes, mode: int = 0o600) -> None:
    # Replace files atomically, including stale symlinks, never their targets.
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_bytes(data)
        staged.chmod(mode)
        staged.replace(path)


def install_services(names: list[str]) -> None:
    """Render the selected systemd units, preserving user drop-ins and activation state."""
    root, python = str(ROOT), sys.executable
    if not root.isprintable() or root.endswith("\\") or root != root.rstrip():
        raise ValueError("The project path cannot be represented safely in WorkingDirectory")
    if not python.isprintable() or any(char in python for char in "\\\"'"):
        raise ValueError("systemd requires an interpreter path without quotes or backslashes")
    # Keep the venv symlink intact. The ExecStart ':' prefix disables $ expansion.
    directory = root.replace("%", "%%")
    values = {
        "@PROJECT_ROOT@": directory,
        "@HOME@": directory.replace("\\", "\\\\").replace('"', '\\"'),
        "@PYTHON@": python.replace("%", "%%"),
    }
    config = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not config.is_absolute():
        config = Path.home() / ".config"
    for name in names:
        source = PROJECT / TEMPLATES[name]
        target = config / "systemd/user" / source.stem
        unit = re.sub("|".join(values), lambda m: values[m[0]], source.read_text(encoding="utf-8"))
        _install(target, unit.encode(), 0o644)
        print(f"Installed {target}")
    print("Run systemctl --user daemon-reload to load the new units.")
