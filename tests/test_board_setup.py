"""Verify HoloStar bootstrap in a temporary home without starting Docker."""
import os
from pathlib import Path
import shlex
import sys
from unittest.mock import Mock

import pytest

from src.holostark.launcher import services


@pytest.fixture
def docker(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "A Python's %HOME%/python"))
    docker = Mock()
    monkeypatch.setattr(services.subprocess, "run", docker)
    return docker


def test_setup_preserves_secret_and_hook_settings(tmp_path, docker):
    hooks = tmp_path / ".codex/hooks.json"
    hooks.parent.mkdir()
    hooks.write_text("existing rules")
    services.setup_board()
    secret = tmp_path / ".config/holostar/db.conf"
    original = secret.read_bytes()
    assert original.startswith(b"initial-password=")
    assert len(original.split(b"=")[1].strip()) == 64
    source = services.PROJECT / "tools/holostar"
    assert docker.call_args.args[0] == [
        "docker", "compose", "-f", str(source / "compose.yaml"), "up", "-d", "--wait"
    ]
    assert docker.call_args.kwargs["env"]["HOME"] == tmp_path.as_posix()
    assert docker.call_args.kwargs["check"]
    shared = tmp_path / ".local/share/holostar"
    for name in ("hook.py", "holostar/agent.py", "holostar/store.py", "holostar/collector.py", "holostar/hook.py"):
        assert (shared / name).read_bytes() == (source / Path(name).name).read_bytes()
    if os.name == "nt":
        assert "%%HOME%%" in (tmp_path / ".local/bin/holostar.cmd").read_text()
    else:
        assert secret.stat().st_mode & 0o777 == 0o600
        helper = tmp_path / ".local/bin/holostar"
        assert helper.stat().st_mode & 0o777 == 0o700
        assert shlex.split(helper.read_text().splitlines()[-1])[1] == sys.executable
    services.setup_board()
    assert secret.read_bytes() == original
    assert hooks.read_text() == "existing rules"


def test_invalid_existing_secret_is_not_replaced(tmp_path, docker):
    secret = tmp_path / ".config/holostar/db.conf"
    secret.parent.mkdir(parents=True)
    secret.touch()
    with pytest.raises(ValueError, match="password file"):
        services.setup_board()
    assert secret.read_bytes() == b""
    docker.assert_not_called()


def test_windows_helper_quotes_python_path(tmp_path, docker, monkeypatch):
    monkeypatch.setattr(services, "system_name", lambda: "windows")
    services.setup_board()
    script = (tmp_path / ".local/bin/holostar.cmd").read_text()
    assert "%%HOME%%" in script
    assert '" -E -s -B -m holostar.agent %*' in script
