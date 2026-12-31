"""Read-only roadmap of one server-selected project for Live Status."""

import json
import os
import re
import stat
import sys
import unicodedata
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from threading import Lock
from time import monotonic

_ROADMAP_BYTES = 128 * 1024
_CACHE_SECONDS = 5


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    clean = "".join(
        " " if unicodedata.category(c).startswith("C") else c for c in value
    )
    return " ".join(clean.split())[:limit]


def _roadmap(data: bytes) -> dict | None:
    try:
        raw = json.loads(data)
    except (ValueError, RecursionError):
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("phases"), list):
        return None
    phases = []
    incomplete = False
    for item in raw["phases"][:40]:
        if not isinstance(item, dict) or not (name := _text(item.get("name"), 80)):
            continue
        state = item.get("state")
        steps = item.get("steps")
        phase = {
            "name": name,
            "state": state if state in ("done", "running", "review") else "open",
            "steps": [
                {"name": title, "done": step.get("done") is True}
                for step in (steps[:20] if isinstance(steps, list) else [])
                if isinstance(step, dict) and (title := _text(step.get("name"), 90))
            ],
        }
        if steps is not None and (
            not isinstance(steps, list) or len(phase["steps"]) != len(steps)
        ):
            incomplete = True
        hours = item.get("hours")
        if (
            isinstance(hours, list)
            and len(hours) == 2
            and all(type(h) in (float, int) for h in hours)
            and 0 <= hours[0] <= hours[1] <= sys.float_info.max
        ):
            phase["hours"] = [float(h) for h in hours]
        phases.append(phase)
    if not phases:
        return None
    result = {"goal": _text(raw.get("goal"), 120), "phases": phases}
    if incomplete or len(phases) != len(raw["phases"]):
        result["incomplete"] = True
    return result


def _allowed(root: Path) -> bool:
    # Without descriptor-relative operations we cannot pin directories during reads.
    if (
        os.open not in os.supports_dir_fd
        or os.stat not in os.supports_dir_fd
        or os.stat not in os.supports_follow_symlinks
        or not hasattr(os, "O_NOFOLLOW")
        or not hasattr(os, "O_DIRECTORY")
    ):
        return False
    if (
        root.anchor != "/"
        or ".." in root.parts
        or "\x00" in str(root)
        or not 3 <= len(root.parts) <= 64
    ):
        return False
    if re.fullmatch(
        r"/(?:mnt/[^/]+(?:/users(?:/[^/]+)?)?|home/[^/]+|users/[^/]+|volumes/[^/]+)",
        root.as_posix(),
        re.IGNORECASE,
    ):
        return False
    home = Path.home()
    return root != home and root not in home.parents


@contextmanager
def _directory(path: Path):
    # Pin every component to avoid following links if a directory is swapped.
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _version(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read(root: Path) -> bytes:
    try:
        with _directory(root / "docs") as folder:
            info = os.stat("roadmap.json", dir_fd=folder, follow_symlinks=False)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or not 0 < info.st_size <= _ROADMAP_BYTES
            ):
                return b""
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open("roadmap.json", flags, dir_fd=folder), "rb") as file:
                version = _version(info)
                if _version(os.fstat(file.fileno())) != version:
                    return b""
                data = file.read(info.st_size)
                if (
                    len(data) == info.st_size
                    and _version(os.fstat(file.fileno())) == version
                ):
                    return data
    except OSError:
        pass
    return b""


class LiveProject:
    """Cache a single roadmap from the configured project root."""

    def __init__(self, root: Path):
        self._root = root if _allowed(root) else None
        self._lock = Lock()
        self._expires = 0.0
        self._roadmap = None

    def snapshot(self) -> dict:
        with self._lock:
            if self._root is not None and monotonic() >= self._expires:
                self._roadmap = _roadmap(_read(self._root))
                self._expires = monotonic() + _CACHE_SECONDS
            return {"roadmap": deepcopy(self._roadmap)}
