"""Read Codex quota observations only from rollouts selected for HoloStark activity."""

import json
import os
import platform
import stat
import tomllib
from datetime import datetime
from pathlib import Path
from threading import Lock
from time import monotonic, time_ns
from typing import BinaryIO, NamedTuple

_MAX_CONFIG = 64 * 1024
_MAX_SOURCES = 8
_MAX_TAIL = 512 * 1024
_MAX_EVENT = 8192
_STALE_MS = 15 * 60_000
_CLOCK_SKEW_MS = 60_000


class _Window(NamedTuple):
    minutes: int
    used_percent: float
    resets_ms: int


class _Reading(NamedTuple):
    source: str
    observed_ms: int
    windows: tuple[_Window, ...]


def _source(path: Path) -> str:
    system = platform.system()
    if system == "Windows":
        return "windows"
    if system == "Linux" and "microsoft" in platform.release().lower():
        drive = path.parts[2] if len(path.parts) >= 3 else ""
        if path.parts[1:2] == ("mnt",) and len(drive) == 1 and drive.isalpha():
            return "windows"
        return "wsl"
    return "local"


def _read_slice(stream: BinaryIO, length: int) -> bytes:
    # A single unbuffered read on a Windows mount in WSL can return just
    # 65,512 bytes. Keep reading the fixed slice, never chasing a growing log.
    data = bytearray()
    while len(data) < length:
        part = stream.read(length - len(data))
        if not part:
            return b""  # The file was truncated during this observation.
        data.extend(part)
    return bytes(data)


def _read(path: Path, *, start: int | None = None) -> bytes:
    """Bound even concurrent appends. For rollouts, keep only newline-terminated records."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb", buffering=0) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            return b""
        if start is None:
            return (
                _read_slice(stream, info.st_size)
                if info.st_size <= _MAX_CONFIG
                else b""
            )
        if start >= info.st_size:
            return b""
        # Include the preceding newline when possible, even at an explicit start offset.
        offset = max(0, start - 1, info.st_size - _MAX_TAIL)
        stream.seek(offset)
        tail = _read_slice(stream, info.st_size - offset)
        if offset or start:
            tail = tail.partition(b"\n")[2]
        return tail.rpartition(b"\n")[0]


def _event(line: bytes, source: str, now: int) -> _Reading | None:
    if (
        len(line) > _MAX_EVENT
        or b'"event_msg"' not in line
        or b'"token_count"' not in line
        or b'"rate_limits"' not in line
    ):
        return None
    try:
        event = json.loads(line)
        if not isinstance(event, dict) or event.get("type") != "event_msg":
            return None
        payload = event.get("payload")
        if not isinstance(payload, dict) or payload.get("type") != "token_count":
            return None
        limits = payload.get("rate_limits")
        if not isinstance(limits, dict) or limits.get("limit_id") not in (
            None,
            "codex",
        ):
            return None
        stamp = datetime.fromisoformat(event.get("timestamp"))
        if stamp.tzinfo is None:
            return None
        observed = int(stamp.timestamp() * 1000)
        if not 0 < observed <= now + _CLOCK_SKEW_MS:
            return None
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None

    windows = {}
    for key in ("primary", "secondary"):
        slot = limits.get(key)
        if not isinstance(slot, dict):
            continue
        minutes = slot.get("window_minutes")
        used = slot.get("used_percent")
        reset = slot.get("resets_at")
        if (
            type(minutes) is int
            and minutes in (300, 10080)
            and type(used) in (float, int)
            and 0 <= used <= 100
            and type(reset) is int
            and reset > 0
            and reset * 1000 >= observed - _CLOCK_SKEW_MS
            and reset * 1000 <= observed + minutes * 60_000 + _CLOCK_SKEW_MS
        ):
            windows.setdefault(minutes, _Window(minutes, float(used), reset * 1000))
    if windows:
        return _Reading(source, observed, tuple(sorted(windows.values())))
    return None


def _latest(config: Path, now: int) -> _Reading | None:
    try:
        sources = tomllib.loads(_read(config).decode("utf-8")).get("sources")
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(sources, list):
        return None
    # Several tracked turns can point at the same rollout.
    selected: dict[Path, int] = {}
    for entry in sources:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            continue
        path = Path(entry["path"])
        start = entry.get("start", 0)
        if (
            type(start) is not int
            or start < 0
            or not path.is_absolute()
            or not path.match(".codex/sessions/*/*/*/rollout-*.jsonl")
        ):
            continue
        if path in selected or len(selected) < _MAX_SOURCES:
            selected[path] = min(start, selected.get(path, start))
    latest = None
    for path, start in selected.items():
        try:
            if path.resolve(strict=True) != path:
                continue
            tail = _read(path, start=start)
        except (OSError, ValueError, RuntimeError):
            continue
        source = _source(path)
        for line in reversed(tail.split(b"\n")):
            reading = _event(line, source, now)
            if reading and (latest is None or reading.observed_ms > latest.observed_ms):
                # Never fill a missing window from a different event or account.
                latest = reading
    return latest


class LiveLimits:
    """Cache only the allowed quota fields, re-evaluating age and reset on every call."""

    def __init__(self, config: Path | None = None, *, cache_seconds: float = 15.0):
        self._config = config or Path.home() / ".config/holostark-agents/activity.toml"
        self._cache_seconds = cache_seconds
        self._lock = Lock()
        self._refresh_at = float("-inf")
        self._reading: _Reading | None = None

    def snapshot(self) -> dict:
        with self._lock:
            if monotonic() >= self._refresh_at:
                self._reading = _latest(self._config, time_ns() // 1_000_000)
                self._refresh_at = monotonic() + self._cache_seconds
            reading = self._reading
        if not reading:
            return {"source": None, "observed_ms": None, "windows": [], "stale": True}
        now = time_ns() // 1_000_000
        return {
            "source": reading.source,
            "observed_ms": reading.observed_ms,
            "windows": [
                dict(window._asdict(), expired=window.resets_ms <= now)
                for window in reading.windows
            ],
            "stale": now - reading.observed_ms >= _STALE_MS
            or all(w.resets_ms <= now for w in reading.windows),
        }
