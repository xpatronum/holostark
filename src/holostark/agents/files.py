"""Bounded local documents and atomic, owner-only writes."""

from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def read_bytes(path: Path, *, max_kib: int = 64) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular {path.name} file")
    with path.open("rb") as stream:
        raw = stream.read(max_kib * 1024 + 1)
    if len(raw) > max_kib * 1024:
        raise ValueError(f"{path.name} exceeds {max_kib} KiB")
    return raw


def read_json(path: Path, *, max_kib: int = 64) -> dict:
    raw = read_bytes(path, max_kib=max_kib)
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"Invalid JSON in {path.name}") from exc
    if isinstance(data, dict):
        return data
    raise ValueError(f"Expected an object in {path.name}")


def write_json(path: Path, data: dict) -> None:
    write_text(path, json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n")


def write_text(path: Path, text: str) -> None:
    """Readers in another process must see either the old snapshot or the new one."""
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
