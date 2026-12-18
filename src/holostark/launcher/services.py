"""Install optional HoloStar tools and user services from the current environment."""
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory

from .platform import PROJECT, ROOT, system_name

TEMPLATES = {
    "lab": "configs/tts/holostark-drama3.service.in",
    "board": "tools/holostar/holostar.service.in",
}


def _install(path: Path, data: bytes, mode: int = 0o600) -> None:
    # Replace files atomically, including stale symlinks, never their targets.
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_bytes(data)
        staged.chmod(mode)
        staged.replace(path)


def setup_board() -> None:
    home = Path.home()
    source = PROJECT / "tools/holostar"
    shared = home / ".local/share/holostar"
    conf = home / ".config/holostar/db.conf"
    conf.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(conf, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        if conf.is_symlink() or not conf.is_file() or not conf.stat().st_size:
            raise ValueError(f"Check the existing HoloStar password file at {conf}")
    else:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
            out.write(f"initial-password={secrets.token_hex(32)}\n")

    (home / ".local/state/holostar/inbox").mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ("agent.py", "collector.py", "store.py", "hook.py"):
        _install(shared / "holostar" / name, (source / name).read_bytes())
    _install(shared / "hook.py", (source / "hook.py").read_bytes())

    # Pin the helper to the same interpreter as the dashboard, even outside a venv.
    bindir = home / ".local/bin"
    if system_name() == "windows":
        python = sys.executable.replace("%", "%%")
        script = ('@echo off\r\nsetlocal DisableDelayedExpansion\r\n'
                  'cd /d "%USERPROFILE%\\.local\\share\\holostar" || exit /b 1\r\n'
                  f'"{python}" -E -s -B -m holostar.agent %*\r\n')
        _install(bindir / "holostar.cmd", script.encode(), 0o700)
    else:
        script = ('#!/bin/sh\nset -eu\ncd "$HOME/.local/share/holostar"\n'
                  f'exec {shlex.quote(sys.executable)} -E -s -B -m holostar.agent "$@"\n')
        _install(bindir / "holostar", script.encode(), 0o700)

    subprocess.run(
        ["docker", "compose", "-f", str(source / "compose.yaml"), "up", "-d", "--wait"],
        env={**os.environ, "HOME": home.as_posix()}, check=True,
    )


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
